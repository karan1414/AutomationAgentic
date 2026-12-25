"""Grants, scoped installation access and migration races on disposable PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet

from packages.core import Failure, Repo
from packages.store import test_auth

empty = test_auth.empty
store = test_auth.store
OWNER = "github:41"
REPO = Repo(12, "https://github.com/example/suite", "main")
GRANT = {
    "access_token": "initial-access",
    "refresh_token": "single-use-refresh",
    "expires_in": 3600,
    "refresh_token_expires_in": 7200,
}


@pytest.fixture
def connected(store, monkeypatch):
    monkeypatch.setenv("VAULT_KEY", Fernet.generate_key().decode())
    store.create_session(41, "user", b"x" * 32)
    store.save_grant(41, GRANT)
    project_id, _ = store.create_project(
        OWNER,
        uuid4(),
        bytes(32),
        dict(
            name="Login",
            installation_id=7,
            staging_url="https://staging.example.org",
            provider="playwright",
            language="typescript",
            mcp_config={"profile": "managed-playwright"},
        ),
        REPO,
        "old",
    )
    return project_id


def test_encrypted_grants_checked_against_user_and_rotated_once(store, connected):
    assert store.user_token(OWNER, None) == GRANT["access_token"]
    store.create_session(43, "other", b"y" * 32)
    store.save_grant(43, {**GRANT, "access_token": "other-access"})
    with store.connect() as conn:
        data = conn.execute("SELECT ciphertext FROM github_grants WHERE github_id=41").fetchone()
        assert all(
            GRANT[field].encode() not in data["ciphertext"]
            for field in ("access_token", "refresh_token")
        )
        conn.execute(
            "UPDATE github_grants SET ciphertext=%s WHERE github_id=43", (data["ciphertext"],)
        )
        conn.execute("UPDATE github_grants SET expires_at=now() WHERE github_id=41")
    with pytest.raises(Failure):
        store.user_token("github:43", None)

    refreshed = []

    def rotate(token):
        refreshed.append(token)
        return {**GRANT, "access_token": "rotated", "refresh_token": "next-refresh"}

    with ThreadPoolExecutor(max_workers=3) as threads:
        tokens = list(threads.map(lambda _: store.user_token(OWNER, rotate), range(3)))
    assert refreshed == ["single-use-refresh"]
    assert tokens == ["rotated"] * 3
    with store.connect() as conn:
        conn.execute("UPDATE github_grants SET expires_at=now() WHERE github_id=41")
    store.user_token(OWNER, rotate)
    assert refreshed[-1] == "next-refresh"


def test_expired_grants_and_temporary_provider_error(store, connected):
    store.save_grant(41, {**GRANT, "expires_in": 5})

    def offline(_):
        raise Failure("unavailable", "Temporary")

    with pytest.raises(Failure, match="Temporary"):
        store.user_token(OWNER, offline)
    assert store.check_connection(OWNER, 7, 12, connected) == 41
    with store.connect() as conn:
        conn.execute("UPDATE github_grants SET expires_at=now(),refresh_expires_at=now()")
    with pytest.raises(Failure, match="Reconnect"):
        store.user_token(OWNER, offline)
    assert not store.project(OWNER, connected)["github_connected"]
    assert store.session(b"x" * 32) is not None


def test_setup_bound_to_active_session(store, connected):
    digest, state = b"x" * 32, b"s" * 32
    store.save_setup(state, digest)
    assert not store.consume_setup(state, b"z" * 32)
    assert store.consume_setup(state, digest)
    assert not store.consume_setup(state, digest)
    store.save_setup(state, digest)
    store.revoke_session(digest)
    assert not store.consume_setup(state, digest)
    store.cleanup_auth()
    with store.connect() as conn:
        assert not conn.execute("SELECT FROM github_setup_states").rowcount


def test_webhook_scoping_and_atomic_cutover(store, connected):
    for args in (
        ("github:42", 7, 12, connected),
        (OWNER, 8, 12, connected),
        (OWNER, 7, 13, connected),
        (OWNER, 7, 12, uuid4()),
    ):
        with pytest.raises(Failure):
            store.check_connection(*args)
    event = {"action": "removed", "installation": {"id": 7}, "repositories_removed": [{"id": 13}]}
    store.webhook(str(uuid4()), "installation_repositories", event)
    assert store.check_connection(OWNER, 7, 12, connected) == 41
    event["repositories_removed"] = [{"id": 12}]
    delivery = str(uuid4())
    assert store.webhook(delivery, "installation_repositories", event)
    with pytest.raises(Failure):
        store.check_connection(OWNER, 7, 12, connected)
    with pytest.raises(Failure):
        store.submit(OWNER, connected, uuid4(), bytes(32), {"kind": "analysis"})
    assert store.reconnect(OWNER, connected, 7, REPO, "new", "old") == "old"
    assert not store.webhook(delivery, "installation_repositories", event)
    assert store.check_connection(OWNER, 7, 12, connected) == 41
    with pytest.raises(Failure, match="Wait"):
        store.rotate(OWNER, connected, REPO, "stale", "old")
    store.submit(OWNER, connected, uuid4(), bytes(32), {"kind": "analysis"})
    with pytest.raises(Failure, match="Wait"):
        store.reconnect(OWNER, connected, 8, REPO, "wrong", "new")
    assert store.project_secret_ref(OWNER, connected) == "new"


@pytest.mark.parametrize("action", ["deleted", "suspend", "revoked"])
def test_revocations_block_workers_and_preserve_history(store, connected, action):
    key = uuid4()
    job = store.submit(OWNER, connected, key, bytes(32), {"kind": "analysis"})
    if action == "revoked":
        store.webhook(
            str(uuid4()), "github_app_authorization", {"action": action, "sender": {"id": 41}}
        )
        with pytest.raises(Failure):
            store.user_token(OWNER, None)
    else:
        store.webhook(str(uuid4()), "installation", {"action": action, "installation": {"id": 7}})
    with pytest.raises(Failure):
        store.check_connection(OWNER, 7, 12, connected)
    assert not store.project(OWNER, connected)["github_connected"]
    assert store.submit(OWNER, connected, key, bytes(32), {"kind": "analysis"})["id"] == job["id"]


def test_disabled_owner_access_fails_closed(store, connected):
    with store.connect() as conn:
        conn.execute("UPDATE auth_users SET active=false")
    with pytest.raises(Failure):
        store.check_connection(OWNER, 7, 12, connected)
    with pytest.raises(Failure):
        store.user_token(OWNER, None)
    with pytest.raises(Failure):
        store.save_grant(41, GRANT)
