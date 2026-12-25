"""Exercise browser OAuth, cookie and tenant boundaries against a real PostgreSQL schema."""

import base64
import hashlib
import hmac
import json
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from apps.api.main import create_app
from apps.api.tests.test_api import (
    API,
    SAMPLE,
    ExampleApp,
    FakeVault,
    check,
    headers,
    settings,
    store,  # noqa: F401
)

AUTH = "/api/v1/auth"
CALLBACK = AUTH + "/github/callback"
ORIGIN = "https://pilot.example.org"
SESSION = "__Host-aa_session"
FLOW = "__Host-aa_oauth"


class Provider:
    def __init__(self):
        self.user = {"id": 42, "login": "alice"}
        self.calls = 0
        self.challenge = None

    def __call__(self, request):
        if request.url == "https://github.com/login/oauth/access_token":
            self.calls += 1
            data = parse_qs(request.content.decode())
            verifier = data["code_verifier"][0].encode()
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier).digest()).decode()
            assert challenge.rstrip("=") == self.challenge
            assert data["redirect_uri"] == [ORIGIN + CALLBACK]
            assert data["client_secret"] == ["client-secret"]
            if data["code"] == ["invalid"]:
                return httpx.Response(200, json={"error": "private GitHub details"})
            return httpx.Response(
                200,
                json={
                    "access_token": "private-token",
                    "refresh_token": "private-refresh",
                    "expires_in": 28800,
                    "refresh_token_expires_in": 15552000,
                },
            )
        assert request.url == "https://api.github.com/user"
        assert request.headers["Authorization"] == "Bearer private-token"
        return httpx.Response(200, json=self.user)


@pytest.fixture
def provider():
    return Provider()


@pytest.fixture
def staging_vault():
    return FakeVault()


@pytest.fixture
def browser(store, provider, staging_vault, monkeypatch):  # noqa: F811
    monkeypatch.setenv("VAULT_KEY", Fernet.generate_key().decode())
    config = replace(
        settings(store.dsn),
        public_origin=ORIGIN,
        github_client_id="public-client",
        github_client_secret="client-secret",
        github_allowed_user_ids=frozenset({42, 43}),
        github_webhook_secret="fixture-key",
    )
    app = create_app(
        config,
        vault=staging_vault,
        github_app=ExampleApp(),
        oauth_transport=httpx.MockTransport(provider),
    )
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client:
        yield client


def start(browser, provider):
    response = browser.get(AUTH + "/github/start", headers={"X-Forwarded-Host": "evil.test"})
    assert response.status_code == 303
    target = urlsplit(response.headers["location"])
    assert target.netloc == "github.com" and target.path == "/login/oauth/authorize"
    params = parse_qs(target.query)
    assert params["redirect_uri"] == [ORIGIN + CALLBACK]
    assert "scope" not in params and "client_secret" not in params
    assert params["code_challenge_method"] == ["S256"]
    provider.challenge = params["code_challenge"][0]
    return params["state"][0]


def login(browser, provider):
    state = start(browser, provider)
    response = browser.get(CALLBACK, params={"state": state, "code": "ok"})
    assert response.status_code == 303 and response.headers["location"] == ORIGIN + "/"
    assert FLOW not in browser.cookies
    cookie = response.headers["set-cookie"]
    assert "Secure" in cookie and "HttpOnly" in cookie and "SameSite=lax" in cookie
    assert "Domain=" not in cookie and "Path=/" in cookie
    session = browser.get(AUTH + "/session")
    assert session.status_code == 200 and session.headers["cache-control"] == "no-store"
    check(browser, "Session", session.json())
    assert "private-token" not in session.text and browser.cookies[SESSION] not in session.text
    assert session.json() == {
        "login": provider.user["login"],
        "github_id": provider.user["id"],
        "csrf_token": session.json()["csrf_token"],
    }
    return {"Origin": ORIGIN, "X-CSRF-Token": session.json()["csrf_token"]}


def test_bearer_is_opt_in_and_loopback_only():
    config = settings("unused")
    for cfg in (
        replace(config, allow_local_bearer=False),
        replace(config, public_origin=ORIGIN),
        replace(config, jwt_issuer="github"),
    ):
        with TestClient(create_app(cfg)) as client:
            assert client.get("/api/v1/capabilities", headers=headers()).status_code == 401
            response = client.get(AUTH + "/github/start", follow_redirects=False)
            assert response.headers["location"] == cfg.public_origin + "/?auth_error=unconfigured"
    for origin in ["http://example.org", "http://localhost@example.org", ORIGIN + "/redirect"]:
        with pytest.raises(ValueError):
            replace(config, public_origin=origin)


def test_state_is_single_use_bound_and_expires(browser, provider, store):  # noqa: F811
    state = start(browser, provider)
    binding = browser.cookies[FLOW]
    with TestClient(browser.app, base_url=ORIGIN, follow_redirects=False) as other:
        other.cookies.set(FLOW, "x" * 43)
        r = other.get(CALLBACK, params={"state": state, "code": "ok"})
        assert r.headers["location"] == ORIGIN + "/?auth_error=expired"
    r = browser.get(CALLBACK, params={"state": state, "error": "access_denied"})
    assert r.headers["location"] == ORIGIN + "/?auth_error=denied"
    browser.cookies.set(FLOW, binding, domain="pilot.example.org")
    r = browser.get(CALLBACK, params={"state": state, "code": "replay"})
    assert r.headers["location"] == ORIGIN + "/?auth_error=expired"
    state = start(browser, provider)
    with store.connect() as conn:
        conn.execute("UPDATE oauth_states SET expires_at=now()-interval '1 minute'")
    r = browser.get(CALLBACK, params={"state": state, "code": "expired"})
    assert r.headers["location"] == ORIGIN + "/?auth_error=expired"
    assert provider.calls == 0 and SESSION not in browser.cookies


def test_failure_redaction_and_pilot_gate(browser, provider, caplog):
    state = start(browser, provider)
    binding = browser.cookies[FLOW]
    r = browser.get(CALLBACK, params={"state": state, "code": "invalid"})
    assert r.headers["location"] == ORIGIN + "/?auth_error=failed"
    assert "private" not in r.text + str(r.headers)
    assert "GitHub login failed: failed" in caplog.text
    assert all(value not in caplog.text for value in (state, binding, "private", "code=invalid"))
    provider.user["id"] = 1001
    r = browser.get(CALLBACK, params={"state": start(browser, provider), "code": "ok"})
    assert r.headers["location"] == ORIGIN + "/?auth_error=forbidden"
    assert browser.get(AUTH + "/session").status_code == 401


def test_refresh_rotation_csrf_and_logout(browser, provider, store):  # noqa: F811
    csrf = login(browser, provider)
    old = browser.cookies[SESSION]
    assert browser.get(AUTH + "/session").json()["csrf_token"] == csrf["X-CSRF-Token"]
    for invalid in ({}, {"Origin": ORIGIN}, {**csrf, "Origin": "https://evil.example.org"}):
        assert browser.post(AUTH + "/logout", headers=invalid).status_code == 403
        r = browser.post(API, json=SAMPLE, headers={**invalid, "Idempotency-Key": str(uuid4())})
        assert r.status_code == 403 and r.json()["code"] == "csrf_invalid"
    new_csrf = login(browser, provider)
    new = browser.cookies[SESSION]
    assert new != old and new_csrf != csrf
    assert browser.post(AUTH + "/logout", headers=csrf).status_code == 403
    assert browser.post(AUTH + "/logout", headers=new_csrf).status_code == 204
    assert SESSION not in browser.cookies
    for value in (old, new):
        assert store.session(hashlib.sha256(value.encode()).digest()) is None
        assert browser.get(API, headers={"Cookie": f"{SESSION}={value}"}).status_code == 401


@pytest.mark.parametrize(
    "mutation",
    [
        "UPDATE auth_sessions SET last_seen_at=now()-interval '9 hours'",
        "UPDATE auth_sessions SET expires_at=now()-interval '1 second'",
        "UPDATE auth_users SET active=false",
    ],
)
def test_expiry_and_disabled_users(browser, provider, store, mutation):  # noqa: F811
    login(browser, provider)
    with store.connect() as conn:
        conn.execute(mutation)
    assert browser.get(AUTH + "/session").status_code == 401
    assert browser.get(API).status_code == 401
    if "active=false" in mutation:
        r = browser.get(CALLBACK, params={"state": start(browser, provider), "code": "ok"})
        assert r.headers["location"] == ORIGIN + "/?auth_error=forbidden"


def test_browser_owner_isolation_survives_login_rename(browser, provider, store):  # noqa: F811
    csrf = login(browser, provider)
    result = browser.post(API, json=SAMPLE, headers={**csrf, "Idempotency-Key": str(uuid4())})
    project = API + "/" + result.json()["id"]
    job = browser.post(
        project + "/jobs",
        json={"kind": "analysis"},
        headers={**csrf, "Idempotency-Key": str(uuid4())},
    ).json()
    claimed = store.claim(job["id"])
    store.update(claimed, stage="analyse", base_sha="a" * 40)
    store.propose(claimed, "Use the login helper")
    approval = project + "/frameworks/1/approval"
    provider.user["id"] = 43
    other = login(browser, provider)
    assert browser.get(project).status_code == 404
    assert browser.put(approval, headers=other, json={"rules": "Denied"}).status_code == 404
    provider.user = {"id": 42, "login": "renamed"}
    owner = login(browser, provider)
    assert browser.get(project).status_code == 200
    assert browser.put(approval, headers=owner, json={"rules": "Accepted"}).status_code == 200


GITHUB = "/api/v1/github"


def test_login_only_mode_discards_grant_and_blocks_connections(store, provider):  # noqa: F811
    config = replace(
        settings(store.dsn),
        public_origin=ORIGIN,
        github_client_id="public-client",
        github_client_secret="client-secret",
        github_allowed_user_ids=frozenset({42}),
        github_app_enabled=False,
    )
    app = create_app(config, oauth_transport=httpx.MockTransport(provider))
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client:
        csrf = login(client, provider)
        assert client.get(API).status_code == 200
        for response in [
            client.get(GITHUB + "/installations"),
            client.post(GITHUB + "/install", headers=csrf),
            client.post(API, headers={**csrf, "Idempotency-Key": str(uuid4())}, json=SAMPLE),
        ]:
            assert response.status_code == 503
            assert response.json()["code"] == "github_unavailable"
            check(client, "Error", response.json())
    with store.connect() as conn:
        assert conn.execute("SELECT 1 FROM github_grants").fetchone() is None


def test_signed_grant_revocation_keeps_browser_session(browser, provider, store):  # noqa: F811
    csrf = login(browser, provider)
    result = browser.post(API, json=SAMPLE, headers={**csrf, "Idempotency-Key": str(uuid4())})
    project = API + "/" + result.json()["id"]
    delivery = {
        "X-GitHub-Delivery": str(uuid4()),
        "X-GitHub-Event": "github_app_authorization",
    }
    for payload, status in [
        (b'{"action":"revoked","sender":{"id":true}}', 422),
        (b'{"action":"revoked","sender":{"id":42}}', 204),
    ]:
        signature = "sha256=" + hmac.digest(b"fixture-key", payload, "sha256").hex()
        response = browser.post(
            GITHUB + "/webhook",
            headers={**delivery, "X-Hub-Signature-256": signature},
            content=payload,
        )
        assert response.status_code == status
        assert browser.get(project).json()["github_connected"] is (status == 422)
    assert browser.get(AUTH + "/session").status_code == 200
    with store.connect() as conn:
        assert conn.execute("SELECT 1 FROM github_grants").fetchone() is None


def test_installation_is_bound_to_browser_and_checked_with_github(browser, provider):
    csrf = login(browser, provider)
    assert browser.post(GITHUB + "/install").status_code == 403

    def setup(**kwargs):
        result = browser.post(GITHUB + "/install", headers=csrf)
        location = urlsplit(result.json()["url"])
        assert (
            location.netloc == "github.com"
            and location.path == "/apps/example-app/installations/new"
        )
        state = parse_qs(location.query)["state"][0]
        return {"state": state, **kwargs}

    def follow(params):
        response = browser.get(GITHUB + "/setup", params=params)
        assert response.status_code == 303
        return response.headers["location"]

    params = setup(installation_id=1)
    csrf = login(browser, provider)
    assert follow(params) == ORIGIN + "/?installation=failed"  # other session
    assert follow(setup(installation_id=99)) == ORIGIN + "/?installation=failed"  # forged
    assert follow(setup(setup_action="request")) == ORIGIN + "/?installation=pending"
    params = setup(installation_id=1)
    assert follow(params) == ORIGIN + "/?installation=connected"
    assert follow(params) == ORIGIN + "/?installation=failed"  # replay


def test_discovery_and_new_project_without_staging_secrets(browser, provider, staging_vault):
    csrf = login(browser, provider)
    installations = GITHUB + "/installations"
    assert browser.get(installations).json()["items"][0]["id"] == 1
    assert browser.get(installations + "/2/repositories").status_code == 403
    repos = installations + "/1/repositories"
    assert browser.get(repos).json()["items"][0]["id"] == 2
    assert browser.get(repos + "/2/branches?page=2").json()["items"] == [{"name": "next"}]
    assert browser.get(repos + "/2/branches?page=0").status_code == 422
    data = {k: v for k, v in SAMPLE.items() if k != "credentials"}
    response = browser.post(API, json=data, headers={**csrf, "Idempotency-Key": str(uuid4())})
    assert response.status_code == 201
    assert response.json()["github_connected"] is True
    assert list(staging_vault.values.values()) == [{}]


def test_webhook_disconnect_deduplication_and_migration(browser, provider, staging_vault, store):  # noqa: F811
    csrf = login(browser, provider)
    result = browser.post(API, json=SAMPLE, headers={**csrf, "Idempotency-Key": str(uuid4())})
    project = API + "/" + result.json()["id"]
    payload = json.dumps(
        {"action": "removed", "installation": {"id": 1}, "repositories_removed": [{"id": 2}]}
    ).encode()
    signature = "sha256=" + hmac.digest(b"fixture-key", payload, "sha256").hex()
    delivery = {
        "X-GitHub-Delivery": str(uuid4()),
        "X-Hub-Signature-256": signature,
        "X-GitHub-Event": "installation_repositories",
    }
    url = GITHUB + "/webhook"
    assert browser.post(url, headers=delivery, content=payload + b" ").status_code == 403
    assert browser.get(project).json()["github_connected"]
    assert browser.post(url, headers=delivery, content=payload).status_code == 204
    assert not browser.get(project).json()["github_connected"]
    assert (
        browser.post(
            project + "/jobs",
            json={"kind": "analysis"},
            headers={**csrf, "Idempotency-Key": str(uuid4())},
        ).status_code
        == 403
    )
    # Simulate an existing disconnected project whose previous vault entry includes a PAT.
    old_ref = next(iter(staging_vault.values))
    staging_vault.values[old_ref]["github_token"] = "legacy"
    reconnect = project + "/installation"
    assert browser.put(reconnect, headers=csrf, json={"installation_id": 999}).status_code == 403
    assert old_ref in staging_vault.values
    assert browser.put(reconnect, headers=csrf, json={"installation_id": 1}).json()[
        "github_connected"
    ]
    assert old_ref not in staging_vault.values
    assert list(staging_vault.values.values()) == [SAMPLE["credentials"]]
    assert browser.post(url, headers=delivery, content=payload).status_code == 204
    assert browser.get(project).json()["github_connected"]  # duplicate delivery had no effect
    assert (
        browser.post(
            project + "/jobs",
            json={"kind": "analysis"},
            headers={**csrf, "Idempotency-Key": str(uuid4())},
        ).status_code
        == 202
    )
    assert browser.put(reconnect, headers=csrf, json={"installation_id": 1}).status_code == 409
    assert list(staging_vault.values.values()) == [SAMPLE["credentials"]]
    assert store.user_token("github:42", None) == "private-token"
