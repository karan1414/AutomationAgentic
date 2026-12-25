"""HTTP through PostgreSQL. No real identity provider, GitHub or vault is used."""

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import time
from uuid import uuid4

import jwt
import psycopg
import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker
from psycopg.conninfo import make_conninfo

from apps.api.main import Settings, create_app
from packages.core import Failure, Repo
from packages.store import Store

SAMPLE = {
    "name": "Login",
    "github_repo_id": 2,
    "installation_id": 1,
    "provider": "playwright",
    "language": "typescript",
    "staging_url": "https://staging.example.org/login",
    "credentials": {"username": "sample", "password": "secret-marker-123"},
}
GEN = {"kind": "generation", "input_type": "test_case", "input_text": "Login. Expect Dashboard."}
API = "/api/v1/projects"
SIGNING = "x" * 32


class FakeVault:
    def __init__(self):
        self.values = {}

    def put(self, credentials):
        key = str(uuid4())
        self.values[key] = credentials
        return key

    def get(self, key):
        return self.values[key]

    def delete(self, key):
        del self.values[key]


class ExampleApp:
    def validate_installation(self, owner, installation_id):
        if installation_id != 1:
            raise Failure("access_denied", "Private details")

    def installations(self, owner, page):
        return {
            "items": [
                {
                    "id": 1,
                    "account": "example",
                    "manage_url": "https://github.com/settings/installations/1",
                }
            ]
        }

    def repositories(self, owner, installation_id, page):
        self.validate_installation(owner, installation_id)
        return {"items": [{"id": 2, "full_name": "example/sample", "default_branch": "main"}]}

    def branches(self, owner, installation_id, github_repo_id, page):
        self.verify(owner, installation_id, github_repo_id, None)
        return {"items": [{"name": "main" if page == 1 else "next"}]}

    def verify(self, owner, installation_id, github_repo_id, branch):
        self.validate_installation(owner, installation_id)
        if github_repo_id != 2:
            raise Failure("repo_changed", "Private details")
        return Repo(2, "https://github.com/example/sample", branch or "main")


def headers(sub="alice", key=None, **claims):
    data = {"sub": sub, "iss": "automation", "aud": "automation-web", "exp": int(time()) + 3600}
    token = jwt.encode({**data, **claims}, SIGNING, algorithm="HS256")
    return {"Authorization": f"Bearer {token}", "Idempotency-Key": str(key or uuid4())}


def settings(dsn):
    return Settings(
        dsn,
        SIGNING,
        "y" * 32,
        ("staging.example.org",),
        allow_local_bearer=True,
        github_app_enabled=True,
        github_app_slug="example-app",
    )


@pytest.fixture
def store():
    dsn = os.getenv("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Provide TEST_DATABASE_URL to run PostgreSQL integration checks")
    schema = f"api_{uuid4().hex}"
    sql = Path(__file__).resolve().parents[3] / "database" / "schema.sql"
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(f"CREATE SCHEMA {schema}")
        try:
            conn.execute(f"SET search_path TO {schema}")
            conn.execute(sql.read_text())
            yield Store(make_conninfo(dsn, options=f"-csearch_path={schema}"))
        finally:
            conn.execute("ROLLBACK")
            conn.execute(f"DROP SCHEMA {schema} CASCADE")


@pytest.fixture
def vault():
    return FakeVault()


@pytest.fixture
def api(store, vault):
    with TestClient(
        create_app(settings(store.dsn), vault=vault, github_app=ExampleApp())
    ) as client:
        client.headers.update(headers())
        yield client


@pytest.fixture
def project(api):
    result = api.post(API, json=SAMPLE)
    assert result.status_code == 201, result.text
    return API + "/" + result.json()["id"]


def check(api, schema, body):
    spec = api.app.openapi()
    validator = Draft202012Validator(spec, format_checker=FormatChecker())
    validator.evolve(schema=spec["components"]["schemas"][schema]).validate(body)


def analysis(api, project, store):
    response = api.post(project + "/jobs", json={"kind": "analysis"}, headers=headers())
    assert response.status_code == 202, response.text
    check(api, "Job", response.json())
    ident = response.json()["id"]
    job = store.claim(ident)
    store.update(job, stage="analyse", base_sha="a" * 40)
    store.propose(job, "Reuse the login page.")
    done = api.get(f"{project}/jobs/{ident}").json()
    check(api, "Job", done)
    assert done["status"] == "succeeded"
    path = f"{project}/frameworks/{done['framework_version']}"
    check(api, "Framework", api.get(path).json())
    return path


def test_no_database_needed_for_identity_and_capabilities():
    with TestClient(create_app(settings("unused"))) as api:
        url = "/api/v1/capabilities"
        for auth in (
            {},
            headers(iss="other"),
            headers(exp=1),
            headers(aud="invalid"),
            {"Authorization": "Bearer malformed"},
        ):
            response = api.get(url, headers=auth)
            assert response.status_code == 401
            check(api, "Error", response.json())
        assert (
            api.get(url, headers=headers()).json()["stacks"][0]["profiles"][0]["browser"]
            == "chromium"
        )
        assert api.get("/openapi.json").json()["openapi"] == "3.1.0"


@pytest.mark.parametrize(
    "changes, code",
    [
        ({"staging_url": "https://user:secret@staging.example.org"}, "invalid_input"),
        ({"staging_url": "https://staging.example.org.other.test"}, "invalid_input"),
        ({"staging_url": "https://staging.example.org:9000"}, "invalid_input"),
        ({"staging_url": "https://staging.example.org?token=secret"}, "invalid_input"),
        ({"mcp_config": {"profile": "other"}}, "invalid_mcp"),
        ({"mcp_config": {"command": "shell"}}, "invalid_mcp"),
        ({"provider": "robot"}, "unsupported_stack"),
        ({"credentials": {"username": "user"}}, "invalid_input"),
        ({"credentials": {"github_token": "bad"}}, "invalid_input"),
        ({"repository_url": "https://github.com/example/other"}, "invalid_input"),
        ({"installation_id": True}, "invalid_input"),
        ({"installation_id": 0}, "invalid_input"),
        ({"installation_id": 123}, "access_denied"),
        ({"github_repo_id": 123}, "invalid_input"),
        ({"base_branch": None}, "invalid_input"),
    ],
)
def test_reject_unsafe_onboarding(api, vault, changes, code):
    response = api.post(API, json={**SAMPLE, **changes})
    assert response.status_code == (403 if code == "access_denied" else 422)
    assert response.json()["code"] == code
    assert "Private details" not in response.text and "secret-marker" not in response.text
    assert not vault.values


def test_idempotency_rotation_and_tenant_scope(api, vault):
    assert api.get("/healthz").status_code == 200
    with ThreadPoolExecutor(2) as pool:
        first, second = list(pool.map(lambda _: api.post(API, json=SAMPLE), range(2)))
    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
    check(api, "Project", first.json())
    assert "secret" not in first.text and len(vault.values) == 1
    project = API + "/" + first.json()["id"]
    assert api.get(API).json()["items"] == [first.json()]
    assert api.get(API, headers=headers("bob")).json()["items"] == []
    assert api.get(project, headers=headers("bob")).status_code == 404
    assert api.get(project + "/jobs", headers=headers("bob")).status_code == 404
    assert (
        api.post(API, json={**SAMPLE, "credentials": {"mcp_token": "other"}}).json()["code"]
        == "key_conflict"
    )
    assert api.post(API, json=SAMPLE, headers=headers()).json()["code"] == "project_exists"
    url = project + "/credentials"
    assert api.put(url, json={"github_token": "other"}).status_code == 422
    assert list(vault.values.values()) == [SAMPLE["credentials"]]
    assert api.put(url, json={"mcp_token": "new"}).status_code == 204
    assert list(vault.values.values()) == [{"mcp_token": "new"}]


def test_concurrent_approval_and_pinning(api, project, store):
    url = project + "/jobs"
    assert api.post(url, json=GEN).json()["code"] == "approval_required"
    assert api.post(url, json={**GEN, "input_text": "password=secret"}).status_code == 422
    path = analysis(api, project, store)
    assert api.get(path, headers=headers("bob")).status_code == 404
    with ThreadPoolExecutor(2) as pool:
        responses = list(
            pool.map(
                lambda rules: api.put(path + "/approval", json={"rules": rules}),
                ("Rule A", "Rule B"),
            )
        )
    assert sorted(r.status_code for r in responses) == [200, 409]
    approved = api.get(path).json()
    check(api, "Framework", approved)
    chosen = approved["approved_rules"]
    assert api.put(path + "/approval", json={"rules": chosen}).json() == approved
    draft = analysis(api, project, store)
    assert api.get(project).json()["active_version"] == 1
    assert api.get(project).json()["latest_version"] == 2
    with ThreadPoolExecutor(2) as pool:
        records = list(pool.map(lambda _: api.post(url, json=GEN), range(2)))
    assert records[0].json() == records[1].json()
    queued = records[0].json()
    check(api, "Job", queued)
    assert queued["framework_version"] == 1
    assert api.post(url, json={"kind": "analysis"}).json()["code"] == "key_conflict"
    assert api.put(draft + "/approval", json={"rules": "New rule"}).status_code == 200
    with ThreadPoolExecutor(2) as pool:
        claims = [claim for claim in pool.map(store.claim, [queued["id"]] * 2) if claim]
    assert len(claims) == 1
    job = claims[0]
    assert job["rules"] == chosen and store.renew(job)
    store.update(job, base_sha="a" * 40, stage="publish", repairs=1)
    store.finish(
        job,
        "succeeded",
        summary="Passed.",
        commit_sha="b" * 40,
        test_result="passed",
        pr_url="https://github.com/example/sample/pull/1",
    )
    final = api.post(url, json=GEN)
    check(api, "Job", final.json())
    assert final.json()["status"] == "succeeded"
    assert api.get(f"{url}/{queued['id']}", headers=headers("bob")).status_code == 404
    assert len(api.get(url).json()["items"]) == 3


def test_lease_expiry_and_proposal_rollback(api, project, store):
    url = project + "/jobs"
    ident = api.post(url, json={"kind": "analysis"}).json()["id"]
    assert (
        api.post(url, json={"kind": "analysis"}, headers=headers()).json()["code"]
        == "analysis_active"
    )
    assert store.queued() == [ident]
    first = store.claim(ident)
    store.update(first, base_sha="a" * 40)
    with pytest.raises(psycopg.errors.CheckViolation):
        store.propose(first, " ")
    assert api.get(f"{url}/{ident}").json()["status"] == "running"
    for attempt in range(1, 4):
        with store.connect() as conn:
            conn.execute(
                "UPDATE jobs SET lease_until=now()-interval '1 second' WHERE id=%s", (ident,)
            )
        assert not store.renew(first)
        with pytest.raises(Failure):
            store.finish(first, "blocked", error_code="needs_input", summary="stale")
        if attempt < 3:
            assert store.queued() == [ident]
            new = store.claim(ident)
            assert new["base_sha"] == "a" * 40 and new["attempts"] == attempt + 1
            with pytest.raises(Failure):
                store.update(first, stage="analyse")
    assert store.queued() == []
    result = api.get(f"{url}/{ident}").json()
    check(api, "Job", result)
    assert result["error_code"] == "timeout"


def test_cursor_is_bound_to_owner_and_collection(api, project, store):
    path = analysis(api, project, store)
    api.put(path + "/approval", json={"rules": "Rules"})
    url = project + "/jobs"
    for _ in range(25):
        assert api.post(url, json=GEN, headers=headers()).status_code == 202
    first = api.get(url).json()
    assert len(first["items"]) == 25
    second = api.get(url, params={"cursor": first["next_cursor"]}).json()
    assert len(second["items"]) == 1 and "next_cursor" not in second
    assert second["items"][0]["kind"] == "analysis"
    assert api.get(API, params={"cursor": first["next_cursor"]}).status_code == 422
    assert (
        api.get(url, headers=headers("bob"), params={"cursor": first["next_cursor"]}).status_code
        == 422
    )
    assert api.get(url, params={"cursor": "invalid"}).status_code == 422


def test_reconcile_interrupted_publication_only_after_final_retry(api, project, store):
    path = analysis(api, project, store)
    api.put(path + "/approval", json={"rules": "Use the helper."})
    ident = api.post(project + "/jobs", json=GEN).json()["id"]
    job = store.claim(ident)
    store.update(
        job,
        base_sha="a" * 40,
        stage="publish",
        repairs=2,
        test_result="passed",
        commit_sha="b" * 40,
    )
    with store.connect() as conn:
        conn.execute("UPDATE jobs SET attempts=3, lease_until=now() WHERE id=%s", (ident,))
    assert store.queued() == [ident]
    retry = store.claim(ident)
    assert retry["reconcile_only"] and retry["commit_sha"] == "b" * 40 and retry["repairs"] == 2
    assert not store.renew(retry)
    with store.connect() as conn:
        conn.execute("UPDATE jobs SET lease_until=now() WHERE id=%s", (ident,))
    assert store.queued() == []
    assert api.get(f"{project}/jobs/{ident}").json()["error_code"] == "timeout"
