"""Script GitHub's HTTP boundary, not the authorization or token issuer code."""

import json
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from packages.core import Failure
from packages.github.app import GitHubApp, InstallationRepository
from packages.github.test_github import REPO, ROOT, SOURCE, FakeRemote

USER_ID = 37
PROJECT = {"owner_id": "github:37", "id": "project", "installation_id": 1}
GRANT = dict(
    access_token="user", refresh_token="refresh", expires_in=3600, refresh_token_expires_in=7200
)


class RemoteApp:
    def __init__(self, remote):
        self.remote = remote
        self.account = {"login": "example", "id": 7, "type": "Organization"}
        self.installation = {
            "id": 1,
            "account": self.account,
            "permissions": {"contents": "write", "pull_requests": "write"},
        }
        self.info = dict(remote.info, owner={"id": 7})
        self.repositories = [self.info]
        self.scopes = []
        self.override = {}
        self.transport = httpx.MockTransport(self.respond)

    def configure(self, tmp_path, monkeypatch):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.public_key = key.public_key()
        path = tmp_path / "app.pem"
        path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        monkeypatch.setenv("GITHUB_PRIVATE_KEY_FILE", str(path))
        monkeypatch.setenv("GITHUB_CLIENT_ID", "fixture")
        monkeypatch.setenv("GITHUB_APP_ENABLED", "1")
        monkeypatch.setenv("GITHUB_ALLOWED_USER_IDS", str(USER_ID))

    def respond(self, request):
        path = request.url.path
        auth = request.headers.get("authorization")
        if path == "/login/oauth/access_token":
            assert request.url.host == "github.com"
            return httpx.Response(200, json=GRANT)
        if request.url.host == "codeload.github.com":
            return self.remote(request)
        assert request.url.host == "api.github.com"
        if path == "/app/installations/1/access_tokens":
            assert request.method == "POST"
            jwt.decode(
                auth.removeprefix("Bearer "),
                self.public_key,
                algorithms=["RS256"],
                issuer="fixture",
            )
            payload = json.loads(request.content)
            assert payload["repository_ids"] == [42]
            self.scopes.append(payload["permissions"])
            token = {
                "repositories": [{"id": 42}],
                "permissions": {**self.scopes[-1], "metadata": "read"},
                "token": "synthetic",
                "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            }
            return httpx.Response(201, json={**token, **self.override})
        if auth != "Bearer user":
            if request.method != "GET":
                assert self.scopes[-1] == {"contents": "write", "pull_requests": "write"}
            return self.remote(request)
        assert request.method == "GET"
        values = {
            "/user": {"id": USER_ID, "login": "pilot"},
            "/user/installations": {"installations": [self.installation], "total_count": 1},
            "/user/installations/1/repositories": {
                "repositories": self.repositories,
                "total_count": len(self.repositories),
            },
            ROOT: self.info,
            ROOT + "/branches": [{"name": "main"}],
            ROOT + "/branches/main": {"commit": {"sha": SOURCE}},
        }
        return httpx.Response(200, json=values[path])


class Connection:
    def user_token(self, owner, refresh):
        assert owner == PROJECT["owner_id"]
        return GRANT["access_token"]

    def check_connection(self, owner, installation, repo, project):
        assert (owner, installation, repo, project) == (PROJECT["owner_id"], 1, 42, "project")
        return USER_ID


@pytest.fixture
def provider(tmp_path, monkeypatch):
    remote = RemoteApp(FakeRemote())
    remote.configure(tmp_path, monkeypatch)
    return remote, GitHubApp(Connection(), transport=remote.transport)


def test_discovery_and_renewed_recovery(provider, tmp_path):
    remote, app = provider
    owner = PROJECT["owner_id"]
    assert app.installations(owner)["items"][0]["manage_url"].endswith(
        "/organizations/example/settings/installations/1"
    )
    assert app.repositories(owner, 1)["items"] == [
        dict(id=42, full_name="example/tests", default_branch="main")
    ]
    assert app.branches(owner, 1, 42)["items"] == [{"name": "main"}]
    assert app.verify(owner, 1, 42) == REPO
    for invalid in [(2, 42), (1, 43)]:
        with pytest.raises(Failure, match="Reconnect"):
            app.verify(owner, *invalid)
    client = InstallationRepository(app, PROJECT)
    assert client.checkout(REPO, tmp_path / "archive").sha == SOURCE
    assert client.recover(REPO, remote.remote.job, lambda **kw: None) is None
    assert remote.scopes == [{"contents": "read"}, {"contents": "write", "pull_requests": "write"}]
    remote.info["permissions"]["push"] = False
    with pytest.raises(Failure):
        client.recover(REPO, remote.remote.job, lambda **kw: None)
    assert len(remote.scopes) == 2  # missed webhook; no token issued


@pytest.mark.parametrize(
    "reason", ["suspension", "upgrade", "removed", "transfer", "read", "pilot", "disabled"]
)
def test_deny_before_issuing(provider, reason, monkeypatch):
    remote, app = provider
    if reason == "suspension":
        remote.installation["suspended_at"] = "now"
    if reason == "upgrade":
        del remote.installation["permissions"]["pull_requests"]
    if reason == "removed":
        remote.repositories = []
    if reason == "transfer":
        remote.info["owner"]["id"] = 9
    if reason == "read":
        remote.info["permissions"] = {}
    if reason == "pilot":
        monkeypatch.setenv("GITHUB_ALLOWED_USER_IDS", "99")
    if reason == "disabled":
        monkeypatch.setenv("GITHUB_APP_ENABLED", "0")
    with pytest.raises(Failure) as e:
        app.job_client(PROJECT, REPO, write=True)
    assert e.value.code == "access_denied" and not remote.scopes


@pytest.mark.parametrize(
    "bad",
    [
        {"repositories": [{"id": 42}, {"id": 2}]},
        {"expires_at": "2001-01-01T00:00:00Z"},
        {"permissions": {"contents": "write"}},
        {"permissions": {"contents": "read", "workflows": "write"}},
        {"permissions": {"contents": "read", "metadata": "write"}},
    ],
)
def test_bad_installation_response(provider, bad):
    remote, app = provider
    remote.override = bad
    with pytest.raises(Failure):
        app.job_client(PROJECT, REPO, write=False)


def test_refresh(monkeypatch):
    def issue(request):
        data = parse_qs(request.content.decode())
        assert data["grant_type"] == ["refresh_token"]
        assert request.url == "https://github.com/login/oauth/access_token"
        if data["refresh_token"] == ["old"]:
            return httpx.Response(200, json=GRANT)
        return httpx.Response(200, json={"error": "bad_refresh_token"})

    monkeypatch.setenv("GITHUB_CLIENT_ID", "fixture")
    monkeypatch.setenv("GITHUB_CLIENT_SECRET", "fixture")
    app = GitHubApp(Connection(), transport=httpx.MockTransport(issue))
    assert app.refresh("old") == GRANT
    with pytest.raises(Failure) as err:
        app.refresh("invalid")
    assert err.value.code == "access_denied"
