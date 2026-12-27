import httpx
import pytest

from packages.core import Failure, Report, Snapshot
from packages.github import GitHub
from packages.github.test_github import COMMIT, PATCH, REPO, SOURCE, FakeRemote
from packages.github.token import TokenRepository, verify_token

PROJECT = dict(github_repo_id=42, repository_url=REPO.repository_url, base_branch="main")


@pytest.mark.parametrize("decision", ["pass", "draft"])
def test_personal_token_publish_is_bound_and_always_draft(tmp_path, decision):
    remote = FakeRemote()

    def transport(request):
        if request.method == "GET" and dict(request.url.params) == {
            "state": "open",
            "per_page": "1",
        }:
            return httpx.Response(200, json=[])
        return remote(request)

    with GitHub("synthetic", transport=httpx.MockTransport(transport)) as gh:
        adapter = TokenRepository(gh, PROJECT)
        assert verify_token(gh, PROJECT) == REPO
        result = adapter.publish(
            REPO,
            Snapshot(tmp_path, SOURCE),
            remote.job,
            PATCH,
            Report(decision, PATCH.digest(), "Checks complete", executed=1),
            remote.job.update,
        )
        assert result.draft is True
        assert result.commit_sha == COMMIT
        assert remote.job["test_result"] == ("passed" if decision == "pass" else "failed")
        assert adapter.recover(REPO, remote.job, remote.job.update) == result
        assert remote.writes.count("/pulls") == 1
        remote.info["id"] = 99
        with pytest.raises(Failure, match="identity changed"):
            adapter.recover(REPO, remote.job, remote.job.update)


def test_worker_does_not_forward_github_token_to_ai_or_runner(monkeypatch):
    from apps.worker import main

    captured = {}
    credentials = {"github_token": "private-marker", "username": "user", "password": "staging"}

    class Vault:
        def get(self, ref):
            return credentials

    class Remote:
        def __init__(self, token):
            captured["github"] = token

        def __enter__(self):
            return self

        def __exit__(self, *_):
            captured["closed"] = True

    def agent(project, creds):
        captured["agent"] = creds

    def runner(project, creds):
        captured["runner"] = creds

    monkeypatch.setenv("LOCAL_DEMO", "1")
    monkeypatch.setattr(main, "FileVault", Vault)
    monkeypatch.setattr(main, "GitHub", Remote)
    monkeypatch.setattr(main, "IsolatedAgent", agent)
    monkeypatch.setattr(main, "Runner", runner)
    with main.dependencies({**PROJECT, "owner_id": "demo:local", "secret_ref": "ref"}) as parts:
        assert isinstance(parts[0], TokenRepository)
        assert "private-marker" in parts[3]  # Included in output redaction.
    assert captured["github"] == "private-marker" and captured["closed"]
    assert captured["agent"] == captured["runner"] == {"username": "user", "password": "staging"}


def test_hosted_analysis_uses_project_model_and_has_no_publication_access(monkeypatch):
    from apps.worker import main

    ai_key = "project-model-secret"
    raw = {
        "github_token": "github_pat_fixture",
        "ai_connection": '{"provider":"openai","model":"model-for-this-project","api_key":"'
        + ai_key
        + '"}',
    }

    class Vault:
        def get(self, ref):
            assert ref == "fixture-ref"
            return raw

    class GitHubClient:
        def __init__(self, token):
            assert token == raw["github_token"]

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

    monkeypatch.setenv("EMAIL_AUTH_URL", "https://fixture.supabase.co")
    monkeypatch.setenv("HERMES_API_KEY", "operator-key-not-for-this-project")
    monkeypatch.setattr(main, "FileVault", Vault)
    monkeypatch.setattr(main, "GitHub", GitHubClient)
    project = {
        **PROJECT,
        "owner_id": "email:fixture:alice",
        "github_access": "token",
        "secret_ref": "fixture-ref",
        "provider": "playwright",
        "language": "typescript",
        "staging_url": None,
        "mcp_config": {"profile": "managed-playwright"},
    }
    with main.dependencies(project) as (github, agent, runner, secrets):
        assert agent.model.environment()["HERMES_API_KEY"] == ai_key
        assert agent.credentials == runner.credentials == {}
        assert set(secrets) == {ai_key, raw["github_token"]}
        with pytest.raises(Failure, match="review workflow"):
            github.recover(REPO, {}, lambda **_: None)
        with pytest.raises(Failure, match="review workflow"):
            github.publish(REPO, None, {}, None, None, lambda **_: None)
