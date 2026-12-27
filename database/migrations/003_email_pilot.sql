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
