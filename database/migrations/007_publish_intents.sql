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
