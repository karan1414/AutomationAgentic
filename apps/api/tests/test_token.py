from dataclasses import replace
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from apps.api.main import create_app
from apps.api.tests.test_api import SAMPLE, ExampleApp, settings, store  # noqa: F401
from packages.core import Failure, Repo
from packages.core.demo import OWNER
from packages.runtime.vault import FileVault


@pytest.fixture
def local(store, tmp_path, monkeypatch):  # noqa: F811
    key = Fernet.generate_key()
    vault = FileVault(tmp_path / "vault", key)
    vault.test_key = key
    repo = Repo(2, "https://github.com/example/sample", "main")
    ref = vault.put({"username": "tester", "password": "staging-value"})
    ident, _ = store.create_project(
        OWNER,
        uuid4(),
        b"x" * 32,
        {**SAMPLE, "mcp_config": {"profile": "managed-playwright", "browser": "chromium"}},
        repo,
        ref,
    )
    config = replace(settings(store.dsn), local_demo=True)
    monkeypatch.setattr("apps.api.main.DemoRepository", ExampleApp)

    class GitHub:
        invalid = set()

        def __init__(self, token):
            if token == "bad" or token in self.invalid:
                raise Failure("access_denied", "Private credential error")

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def verify(self, url, branch):
            return repo

        def request(self, *args, **kwargs):
            return []

    monkeypatch.setattr("apps.api.main.GitHub", GitHub)
    with TestClient(
        create_app(config, store=store, vault=vault), base_url=config.public_origin
    ) as api:
        csrf = api.get("/api/v1/auth/session").json()["csrf_token"]
        api.headers.update({"Origin": config.public_origin, "X-CSRF-Token": csrf})
        yield api, f"/api/v1/projects/{ident}", store, vault, GitHub


def test_save_replace_restart_and_preserve_other_credentials(local):
    api, path, database, vault, gh = local
    ident = path.rsplit("/", 1)[1]
    endpoint = path + "/github-token"
    assert api.get(endpoint).json() == {"status": "not_connected"}
    assert api.put(endpoint, json={"github_token": "bad"}).status_code == 403
    assert api.get(endpoint).json() == {"status": "not_connected"}
    for token in ("token-one", "token-two"):
        response = api.put(endpoint, json={"github_token": token})
        assert response.status_code == 204 and not response.content
        assert api.get(endpoint).json() == {"status": "connected"}
    reference = database.project_secret_ref(OWNER, ident)
    # A fresh vault instance decrypts the saved value, without the previous process.
    saved = FileVault(vault.root, vault.test_key)
    assert saved.get(reference) == {
        "username": "tester",
        "password": "staging-value",
        "github_token": "token-two",
    }
    assert b"token-two" not in (vault.root / reference).read_bytes()
    assert "token-two" not in api.get(path).text + api.get("/api/v1/projects").text
    assert api.put(endpoint, json={"github_token": "bad"}).status_code == 403
    assert database.project_secret_ref(OWNER, ident) == reference
    assert (
        api.put(
            path + "/credentials", json={"username": "new", "password": "new-staging"}
        ).status_code
        == 204
    )
    saved = vault.get(database.project_secret_ref(OWNER, ident))
    assert saved == {"username": "new", "password": "new-staging", "github_token": "token-two"}
    gh.invalid.add("token-two")
    assert api.get(endpoint).json() == {"status": "reconnect_required"}


def test_token_replacement_fenced_by_active_job_and_scope(local):
    api, path, database, vault, _ = local
    endpoint = path + "/github-token"
    assert api.put(endpoint, json={"github_token": "token-one"}).status_code == 204
    ident = path.rsplit("/", 1)[1]
    old = database.project_secret_ref(OWNER, ident)
    response = api.post(
        path + "/jobs", json={"kind": "analysis"}, headers={"Idempotency-Key": str(uuid4())}
    )
    assert response.status_code == 202
    assert api.put(endpoint, json={"github_token": "token-two"}).status_code == 409
    assert database.project_secret_ref(OWNER, ident) == old
    assert len(list(vault.root.iterdir())) == 1
    assert (
        api.put(
            f"/api/v1/projects/{uuid4()}/github-token", json={"github_token": "token-two"}
        ).status_code
        == 404
    )
    assert api.put(endpoint, json={"github_token": "Bearer token"}).status_code == 422
