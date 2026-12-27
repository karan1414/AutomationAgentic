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
