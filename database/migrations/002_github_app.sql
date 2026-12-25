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
