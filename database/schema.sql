-- Initial migration. Apply once to an empty PostgreSQL 16 database as the migration owner.
BEGIN;

CREATE TABLE projects (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id text NOT NULL CHECK (btrim(owner_id) <> ''), -- verified issuer + subject
    name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 100),
    github_repo_id bigint NOT NULL CHECK (github_repo_id > 0),
    repository_url text NOT NULL CHECK (repository_url ~ '^https://github[.]com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$'),
    base_branch text NOT NULL CHECK (base_branch <> ''),
    staging_url text NOT NULL CHECK (staging_url LIKE 'https://%'),
    provider text NOT NULL,
    language text NOT NULL,
    CHECK (provider = 'playwright' AND language = 'typescript'),
    mcp_config jsonb NOT NULL DEFAULT '{"profile":"managed-playwright"}'
        CHECK (jsonb_typeof(mcp_config) = 'object'
            AND mcp_config - 'profile' - 'browser' = '{}'::jsonb
            AND jsonb_typeof(mcp_config->'profile') IS NOT DISTINCT FROM 'string'
            AND mcp_config->>'profile' ~ '^[a-z0-9-]{1,64}$'
            AND (NOT (mcp_config ? 'browser') OR
                 mcp_config->'browser' IN ('"chromium"', '"firefox"', '"webkit"'))),
    secret_ref text NOT NULL UNIQUE CHECK (secret_ref <> ''), -- opaque vault ID, never a token
    create_key uuid NOT NULL,
    create_digest bytea NOT NULL CHECK (octet_length(create_digest) = 32),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (owner_id, create_key),
    UNIQUE (owner_id, github_repo_id, base_branch)
);

CREATE INDEX projects_by_owner ON projects (owner_id, created_at DESC, id DESC);

-- A version starts as a proposal. Only an approved version can satisfy a generation FK.
CREATE TABLE frameworks (
    project_id uuid NOT NULL REFERENCES projects(id),
    version integer NOT NULL CHECK (version > 0),
    analysis_id uuid NOT NULL UNIQUE,
    source_sha text NOT NULL CHECK (source_sha ~ '^[0-9a-f]{40}$'),
    proposed_rules text NOT NULL CHECK (char_length(proposed_rules) <= 50000 AND proposed_rules ~ '[^[:space:]]'),
    approved_rules text CHECK (char_length(approved_rules) <= 50000 AND approved_rules ~ '[^[:space:]]'),
    approved_by text,
    approved_at timestamptz,
    approved boolean GENERATED ALWAYS AS (approved_at IS NOT NULL) STORED,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, version),
    UNIQUE (project_id, version, approved),
    CHECK (num_nonnulls(approved_rules, approved_by, approved_at) IN (0, 3))
);

CREATE FUNCTION protect_framework() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.approved_at IS NOT NULL THEN
            RAISE EXCEPTION 'insert a proposal first';
        END IF;
    ELSIF OLD.approved_at IS NOT NULL OR NEW.approved_at IS NULL OR
        ROW(NEW.project_id, NEW.version, NEW.analysis_id, NEW.source_sha, NEW.proposed_rules, NEW.created_at)
        IS DISTINCT FROM
        ROW(OLD.project_id, OLD.version, OLD.analysis_id, OLD.source_sha, OLD.proposed_rules, OLD.created_at)
    THEN
        RAISE EXCEPTION 'only the first approval may change a proposal';
    END IF;
    IF NEW.approved_at IS NOT NULL AND NEW.approved_by IS DISTINCT FROM
        (SELECT owner_id FROM projects WHERE id = NEW.project_id) THEN
        RAISE EXCEPTION 'only the project owner can approve';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER framework_guard BEFORE INSERT OR UPDATE ON frameworks
    FOR EACH ROW EXECUTE FUNCTION protect_framework();

-- The queued rows double as a durable dispatch list; Redis contains job IDs only.
CREATE TABLE jobs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects(id),
    request_key uuid NOT NULL,
    request_digest bytea NOT NULL CHECK (octet_length(request_digest) = 32),
    kind text NOT NULL CHECK (kind IN ('analysis','generation')),
    framework_version integer,
    requires_approval boolean GENERATED ALWAYS AS (kind = 'generation') STORED,
    FOREIGN KEY (project_id, framework_version, requires_approval)
        REFERENCES frameworks(project_id, version, approved),
    input_type text CHECK (input_type IN ('feature','test_case')),
    input_text text CHECK (char_length(input_text) <= 100000 AND input_text ~ '[^[:space:]]'),
    CHECK ((kind = 'analysis' AND num_nonnulls(framework_version,input_type,input_text) = 0)
        OR (kind = 'generation' AND num_nonnulls(framework_version,input_type,input_text) = 3)),
    status text NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued','running','blocked','failed','succeeded','draft_pr')),
    stage text NOT NULL DEFAULT 'pending'
        CHECK (stage IN ('pending','checkout','analyse','retrieve','inspect','generate','verify','publish')),
    base_sha text CHECK (base_sha ~ '^[0-9a-f]{40}$'),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    repairs integer NOT NULL DEFAULT 0 CHECK (repairs BETWEEN 0 AND 2),
    lease_id uuid,
    lease_until timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    error_code text CHECK (error_code IN ('needs_input','access_denied','repo_changed',
        'mcp_unavailable','locator_unverified','unsafe_change','timeout',
        'verification_failed','publication_failed','internal_error')),
    summary text, -- sanitised user-facing text only
    test_result text CHECK (test_result IN ('passed','failed')),
    commit_sha text CHECK (commit_sha ~ '^[0-9a-f]{40}$'),
    pr_url text CHECK (pr_url ~ '^https://github[.]com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*$'),
    UNIQUE (project_id, request_key),
    UNIQUE (project_id, id, kind, base_sha, status),
    CHECK ((kind = 'analysis' AND stage IN ('pending','checkout','analyse'))
        OR (kind = 'generation' AND stage <> 'analyse')),
    CHECK (status NOT IN ('succeeded','draft_pr') OR
        stage = CASE WHEN kind = 'analysis' THEN 'analyse' ELSE 'publish' END),
    CHECK ((status = 'running' AND num_nonnulls(lease_id,lease_until) = 2)
        OR (status <> 'running' AND num_nonnulls(lease_id,lease_until) = 0)),
    CHECK ((status IN ('blocked','failed','succeeded','draft_pr')) = (finished_at IS NOT NULL)),
    CHECK ((status IN ('blocked','failed')) = (error_code IS NOT NULL)),
    CHECK (status NOT IN ('blocked','failed') OR summary IS NOT NULL),
    CHECK (kind <> 'analysis' OR (repairs = 0 AND status <> 'draft_pr'
        AND num_nonnulls(test_result,commit_sha,pr_url) = 0)),
    CHECK (status NOT IN ('succeeded','draft_pr') OR base_sha IS NOT NULL),
    CHECK ((pr_url IS NOT NULL) = (kind = 'generation' AND status IN ('succeeded','draft_pr'))),
    CHECK (pr_url IS NULL OR (commit_sha IS NOT NULL AND test_result IS NOT DISTINCT FROM
        CASE WHEN status = 'succeeded' THEN 'passed' ELSE 'failed' END))
);

ALTER TABLE frameworks ADD COLUMN analysis_kind text GENERATED ALWAYS AS ('analysis'::text) STORED,
    ADD analysis_status text GENERATED ALWAYS AS ('succeeded'::text) STORED,
    ADD FOREIGN KEY (project_id, analysis_id, analysis_kind, source_sha, analysis_status)
        REFERENCES jobs(project_id, id, kind, base_sha, status);

-- Expose the output of analysis without using the generation-only input column.
CREATE VIEW job_results AS
    SELECT j.id, j.project_id, j.kind, j.status, j.stage,
           coalesce(j.framework_version, f.version) AS framework_version,
           j.attempts, j.repairs, j.base_sha, j.commit_sha, j.test_result,
           j.pr_url, j.summary, j.error_code, j.created_at, j.finished_at
      FROM jobs j LEFT JOIN frameworks f ON j.id = f.analysis_id;

CREATE VIEW project_versions AS
    SELECT project_id, max(version) AS latest_version,
           max(version) FILTER (WHERE approved) AS active_version
      FROM frameworks GROUP BY project_id;

CREATE UNIQUE INDEX one_active_analysis ON jobs(project_id)
    WHERE kind = 'analysis' AND status IN ('queued','running');
CREATE INDEX jobs_history ON jobs(project_id, created_at DESC, id DESC);
CREATE INDEX dispatch_queue ON jobs(created_at) WHERE status = 'queued';
CREATE INDEX expired_leases ON jobs(lease_until) WHERE status = 'running';

-- 001_auth: additive, no rewrite of existing project owners or approval history.
CREATE TABLE schema_migrations (
    version text PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE auth_users (
    github_id bigint PRIMARY KEY CHECK (github_id > 0),
    login text CHECK (btrim(login) <> ''), -- unknown until first login for operator-bound IDs
    legacy_owner_id text CHECK (btrim(legacy_owner_id) <> ''),
    owner_id text GENERATED ALWAYS AS
        (coalesce(legacy_owner_id, 'github:' || github_id::text)) STORED UNIQUE NOT NULL,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE FUNCTION protect_identity() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.github_id <> OLD.github_id OR NEW.legacy_owner_id IS DISTINCT FROM OLD.legacy_owner_id THEN
        RAISE EXCEPTION 'GitHub account and owner binding are immutable';
    END IF;
    IF OLD.active AND NOT NEW.active THEN
        UPDATE auth_sessions SET revoked_at=now() WHERE github_id=OLD.github_id AND revoked_at IS NULL;
    END IF;
    NEW.updated_at := now();
    RETURN NEW;
END $$;

CREATE TRIGGER auth_identity_guard BEFORE UPDATE ON auth_users
    FOR EACH ROW EXECUTE FUNCTION protect_identity();

CREATE TABLE auth_sessions (
    digest bytea PRIMARY KEY CHECK (octet_length(digest) = 32),
    github_id bigint NOT NULL REFERENCES auth_users(github_id),
    created_at timestamptz NOT NULL DEFAULT now(),
    last_seen_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL DEFAULT now() + interval '7 days',
    revoked_at timestamptz
);
CREATE INDEX auth_sessions_by_user ON auth_sessions(github_id);
CREATE INDEX auth_sessions_by_expiry ON auth_sessions(expires_at);
CREATE INDEX auth_sessions_by_activity ON auth_sessions(last_seen_at);

CREATE TABLE oauth_states (
    state_digest bytea PRIMARY KEY CHECK (octet_length(state_digest) = 32),
    browser_digest bytea NOT NULL CHECK (octet_length(browser_digest) = 32),
    verifier text NOT NULL CHECK (btrim(verifier) <> ''),
    expires_at timestamptz NOT NULL DEFAULT now() + interval '10 minutes'
);
CREATE INDEX oauth_states_by_expiry ON oauth_states(expires_at);

INSERT INTO schema_migrations(version) VALUES ('001_auth');

-- 002_github_app: retain legacy vault references, but never use them for GitHub.
ALTER TABLE projects
    ADD COLUMN installation_id bigint CHECK (installation_id > 0),
    ADD COLUMN github_connected boolean NOT NULL DEFAULT false,
    ADD CONSTRAINT connected_installation CHECK (NOT github_connected OR installation_id IS NOT NULL);
CREATE INDEX projects_by_installation ON projects(installation_id, github_repo_id)
    WHERE installation_id IS NOT NULL;

-- Both OAuth tokens and the numeric user ID are authenticated together in the ciphertext.
CREATE TABLE github_grants (
    github_id bigint PRIMARY KEY REFERENCES auth_users(github_id),
    ciphertext bytea NOT NULL,
    expires_at timestamptz NOT NULL,
    refresh_expires_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE github_setup_states (
    state_digest bytea PRIMARY KEY CHECK (octet_length(state_digest) = 32),
    session_digest bytea NOT NULL REFERENCES auth_sessions(digest) ON DELETE CASCADE,
    expires_at timestamptz NOT NULL DEFAULT now() + interval '10 minutes'
);
CREATE INDEX github_setup_expiry ON github_setup_states(expires_at);
CREATE INDEX github_setup_session ON github_setup_states(session_digest);

-- Payloads can contain private metadata. Retain only delivery IDs and timestamps.
CREATE TABLE github_deliveries (
    delivery uuid PRIMARY KEY,
    received_at timestamptz NOT NULL DEFAULT now()
);

INSERT INTO schema_migrations(version) VALUES ('002_github_app');

-- 003_email_pilot
CREATE TABLE email_sessions (
    digest bytea PRIMARY KEY CHECK (octet_length(digest) = 32),
    subject uuid NOT NULL,
    email text NOT NULL,
    issuer text NOT NULL,
    expires_at timestamptz NOT NULL DEFAULT now() + interval '7 days',
    last_seen_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX email_sessions_expiry ON email_sessions(expires_at);

CREATE TABLE email_link_requests (
    email_digest bytea NOT NULL CHECK (octet_length(email_digest) = 32),
    requested_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX email_link_requests_recent ON email_link_requests(requested_at);

ALTER TABLE projects
    ALTER COLUMN staging_url DROP NOT NULL,
    ADD COLUMN github_access text NOT NULL DEFAULT 'installation'
        CHECK (github_access IN ('installation', 'token')),
    ADD CONSTRAINT staging_required_for_legacy CHECK (staging_url IS NOT NULL OR github_access = 'token'),
    DROP CONSTRAINT connected_installation,
    ADD CONSTRAINT connected_installation CHECK (
        NOT github_connected OR (github_access = 'token' AND installation_id IS NULL)
        OR (github_access = 'installation' AND installation_id IS NOT NULL)
    );

INSERT INTO schema_migrations(version) VALUES ('003_email_pilot');

-- 004_repository_findings
ALTER TABLE frameworks ADD COLUMN findings jsonb CHECK (jsonb_typeof(findings) = 'object');

CREATE OR REPLACE FUNCTION protect_framework() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.approved_at IS NOT NULL THEN
            RAISE EXCEPTION 'insert a proposal first';
        END IF;
    ELSIF OLD.approved_at IS NOT NULL OR NEW.approved_at IS NULL OR
        ROW(NEW.project_id, NEW.version, NEW.analysis_id, NEW.source_sha, NEW.proposed_rules, NEW.findings, NEW.created_at)
        IS DISTINCT FROM
        ROW(OLD.project_id, OLD.version, OLD.analysis_id, OLD.source_sha, OLD.proposed_rules, OLD.findings, OLD.created_at)
    THEN
        RAISE EXCEPTION 'only the first approval may change a proposal';
    END IF;
    IF NEW.approved_at IS NOT NULL AND NEW.approved_by IS DISTINCT FROM
        (SELECT owner_id FROM projects WHERE id = NEW.project_id) THEN
        RAISE EXCEPTION 'only the project owner can approve';
    END IF;
    RETURN NEW;
END $$;

INSERT INTO schema_migrations(version) VALUES ('004_repository_findings');

-- 005_verification_batches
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

-- 006_draft_publication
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

-- 007_publish_intents
CREATE TABLE publish_intents (
    project_id uuid NOT NULL REFERENCES projects(id),
    request_key uuid NOT NULL,
    request_digest bytea NOT NULL CHECK (octet_length(request_digest) = 32),
    attempt_id uuid NOT NULL REFERENCES jobs(id),
    PRIMARY KEY (project_id, request_key)
);

INSERT INTO publish_intents(project_id, request_key, request_digest, attempt_id)
SELECT project_id, request_key, request_digest, id FROM jobs WHERE publish_batch_id IS NOT NULL;

CREATE TABLE analysis_preflights (
    owner_id text NOT NULL,
    requested_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX analysis_preflights_recent ON analysis_preflights(owner_id, requested_at);
CREATE INDEX analysis_preflights_expiry ON analysis_preflights(requested_at);

INSERT INTO schema_migrations(version) VALUES ('007_publish_intents');
COMMIT;
