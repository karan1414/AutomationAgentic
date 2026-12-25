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
