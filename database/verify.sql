-- Run after schema.sql in a disposable database. All fixtures roll back.
BEGIN;
DO $$
DECLARE
    p uuid;
    other_project uuid;
    analysis uuid;
    run uuid;
    digest bytea := decode(repeat('00',32),'hex');
    sha text := repeat('a',40);
    request uuid := gen_random_uuid();
BEGIN
    INSERT INTO projects(owner_id,name,github_repo_id,repository_url,base_branch,
        staging_url,provider,language,secret_ref,create_key,create_digest)
    VALUES ('issuer:alice','Shop',1,'https://github.com/example/shop','main',
        'https://staging.example.org','playwright','typescript','fixture-a',gen_random_uuid(),digest)
    RETURNING id INTO p;

    BEGIN
        UPDATE projects SET mcp_config='{"profile":"managed-playwright","command":"arbitrary"}' WHERE id=p;
        RAISE EXCEPTION 'unapproved MCP field accepted';
    EXCEPTION WHEN check_violation THEN NULL; END;

    INSERT INTO projects(owner_id,name,github_repo_id,repository_url,base_branch,
        staging_url,provider,language,secret_ref,create_key,create_digest)
    SELECT 'issuer:bob',name,github_repo_id,repository_url,base_branch,staging_url,
        provider,language,'fixture-b',gen_random_uuid(),digest FROM projects WHERE id=p
    RETURNING id INTO other_project;

    INSERT INTO jobs(project_id,request_key,request_digest,kind)
        VALUES(p,gen_random_uuid(),digest,'analysis') RETURNING id INTO analysis;
    BEGIN
        INSERT INTO jobs(project_id,request_key,request_digest,kind)
            VALUES(p,gen_random_uuid(),digest,'analysis');
        RAISE EXCEPTION 'duplicate active analysis accepted';
    EXCEPTION WHEN unique_violation THEN NULL; END;
    UPDATE jobs SET base_sha=sha WHERE id=analysis;
    BEGIN
        INSERT INTO frameworks(project_id,version,analysis_id,source_sha,proposed_rules)
            VALUES(p,1,analysis,sha,'Incomplete analysis');
        RAISE EXCEPTION 'unfinished analysis accepted';
    EXCEPTION WHEN foreign_key_violation THEN NULL; END;
    UPDATE jobs SET status='succeeded',stage='analyse',finished_at=now() WHERE id=analysis;
    INSERT INTO frameworks(project_id,version,analysis_id,source_sha,proposed_rules)
        VALUES(p,1,analysis,sha,'Use existing sign-in helper');
    BEGIN
        INSERT INTO jobs(project_id,request_key,request_digest,kind,framework_version,input_type,input_text)
            VALUES(p,request,digest,'generation',1,'feature','Feature: Login');
        RAISE EXCEPTION 'draft accepted for generation';
    EXCEPTION WHEN foreign_key_violation THEN NULL; END;
    BEGIN
        UPDATE frameworks SET approved_rules='Wrong user',approved_by='issuer:bob',approved_at=now()
            WHERE project_id=p AND version=1;
        RAISE EXCEPTION 'wrong owner accepted';
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM <> 'only the project owner can approve' THEN RAISE; END IF;
    END;
    UPDATE frameworks SET approved_rules='Reuse LoginPage.signIn',approved_by='issuer:alice',approved_at=now()
        WHERE project_id=p AND version=1;
    BEGIN
        UPDATE frameworks SET approved_rules='Overwritten' WHERE project_id=p AND version=1;
        RAISE EXCEPTION 'approved rules were mutable';
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM <> 'only the first approval may change a proposal' THEN RAISE; END IF;
    END;
    BEGIN
        INSERT INTO jobs(project_id,request_key,request_digest,kind,framework_version,input_type,input_text)
            VALUES(other_project,request,digest,'generation',1,'feature','Feature: Login');
        RAISE EXCEPTION 'cross-project framework accepted';
    EXCEPTION WHEN foreign_key_violation THEN NULL; END;
    INSERT INTO jobs(project_id,request_key,request_digest,kind,framework_version,input_type,input_text)
        VALUES(p,request,digest,'generation',1,'test_case','Sign in and expect dashboard') RETURNING id INTO run;
    INSERT INTO jobs(project_id,request_key,request_digest,kind,status,stage,base_sha,finished_at)
        VALUES(p,gen_random_uuid(),digest,'analysis','succeeded','analyse',sha,now()) RETURNING id INTO analysis;
    INSERT INTO frameworks(project_id,version,analysis_id,source_sha,proposed_rules)
        VALUES(p,2,analysis,sha,'New proposal');
    IF NOT EXISTS (SELECT FROM project_versions WHERE project_id=p AND latest_version=2 AND active_version=1)
        OR NOT EXISTS (SELECT FROM job_results WHERE id=analysis AND framework_version=2) THEN
        RAISE EXCEPTION 'draft and active versions confused';
    END IF;
    UPDATE frameworks SET approved_rules='New rules',approved_by='issuer:alice',approved_at=now()
        WHERE project_id=p AND version=2;
    IF NOT EXISTS (SELECT FROM job_results WHERE id=run AND framework_version=1) THEN
        RAISE EXCEPTION 'queued job lost its original rules';
    END IF;
    BEGIN
        INSERT INTO jobs(project_id,request_key,request_digest,kind,framework_version,input_type,input_text)
            VALUES(p,request,digest,'generation',1,'test_case','Sign in and expect dashboard');
        RAISE EXCEPTION 'request duplicated';
    EXCEPTION WHEN unique_violation THEN NULL; END;
    UPDATE jobs SET status='running',lease_id=gen_random_uuid(),lease_until=now()+interval '1 minute',
        attempts=1,base_sha=sha,stage='verify' WHERE id=run;
    BEGIN
        UPDATE jobs SET repairs=3 WHERE id=run;
        RAISE EXCEPTION 'third repair accepted';
    EXCEPTION WHEN check_violation THEN NULL; END;
    BEGIN
        UPDATE jobs SET status='succeeded',stage='publish',lease_id=NULL,lease_until=NULL,finished_at=now(),
            commit_sha=sha,pr_url='https://github.com/example/shop/pull/1',test_result='failed' WHERE id=run;
        RAISE EXCEPTION 'failed checks marked successful';
    EXCEPTION WHEN check_violation THEN NULL; END;
    UPDATE jobs SET status='draft_pr',stage='publish',lease_id=NULL,lease_until=NULL,finished_at=now(),
        commit_sha=sha,pr_url='https://github.com/example/shop/pull/1',test_result='failed' WHERE id=run;
END $$;
ROLLBACK;
