"""Check clean installs and legacy upgrades against real PostgreSQL, in isolated schemas."""

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from packages.core import Failure
from packages.store import Store

DATABASE = Path(__file__).resolve().parents[2] / "database"
FRESH = (DATABASE / "schema.sql").read_text()
MIGRATION = (DATABASE / "migrations/001_auth.sql").read_text()


GITHUB_MIGRATION = (DATABASE / "migrations/002_github_app.sql").read_text()
EMAIL_MIGRATION = (DATABASE / "migrations/003_email_pilot.sql").read_text()
FINDINGS_MIGRATION = (DATABASE / "migrations/004_repository_findings.sql").read_text()
BATCH_MIGRATION = (DATABASE / "migrations/005_verification_batches.sql").read_text()
PUBLICATION_MIGRATION = (DATABASE / "migrations/006_draft_publication.sql").read_text()


INTENTS_MIGRATION = (DATABASE / "migrations/007_publish_intents.sql").read_text()

def test_bootstrap_includes_auth_migration():
    # Fresh bootstrap is a standalone SQL file for both psycopg and psql.
    assert MIGRATION in FRESH
    assert GITHUB_MIGRATION in FRESH
    assert EMAIL_MIGRATION in FRESH
    assert FINDINGS_MIGRATION in FRESH
    assert BATCH_MIGRATION in FRESH
    assert PUBLICATION_MIGRATION in FRESH
    assert INTENTS_MIGRATION in FRESH


@pytest.fixture
def empty():
    dsn = os.getenv("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Requires PostgreSQL")
    schema = "storage_" + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(f"CREATE SCHEMA {schema}")
        try:
            yield Store(make_conninfo(dsn, options=f"-csearch_path={schema}"))
        finally:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")


@pytest.fixture
def store(empty):
    with empty.connect() as conn:
        conn.execute(FRESH)
    return empty


def test_populated_upgrade_preserves_owner_and_approval_history(empty):
    with empty.connect() as conn:
        conn.execute(FRESH.split(MIGRATION)[0] + "COMMIT;")
        # Use the original SQL acceptance fixtures to populate historical rows.
        conn.execute((DATABASE / "verify.sql").read_text().replace("ROLLBACK;", "COMMIT;"))

        def history():
            return [
                conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()
                for table in ("projects", "frameworks", "jobs")
            ]

        before = history()
        conn.execute(MIGRATION)
        conn.execute(GITHUB_MIGRATION)
        conn.execute(EMAIL_MIGRATION)
        conn.execute(FINDINGS_MIGRATION)
        conn.execute(BATCH_MIGRATION)
        conn.execute(PUBLICATION_MIGRATION)
        conn.execute(INTENTS_MIGRATION)
        for row in before[0]:
            row.update(installation_id=None, github_connected=False, github_access="installation")
        for row in before[1]:
            row["findings"] = None
        for row in before[2]:
            row.update(review_only=False, work_items=1, publish_batch_id=None, review_digest=None)
        # An operator, not a user's first login, binds legacy ownership.
        conn.execute("INSERT INTO auth_users(github_id,legacy_owner_id) VALUES (41,'issuer:alice')")
    first = empty.create_session(41, "first", b"a" * 32)
    assert first["owner_id"] == "issuer:alice"
    assert empty.create_session(42, "unrelated", b"b" * 32)["owner_id"] == "github:42"
    assert empty.projects("github:42") == []
    with empty.connect() as conn:
        assert history() == before
        assert conn.execute("SELECT count(*) AS n FROM frameworks WHERE approved").fetchone()["n"]
        for pair in ((41, "issuer:bob"), (42, "issuer:bob"), (43, "issuer:alice")):
            with pytest.raises(psycopg.errors.UniqueViolation), conn.transaction():
                conn.execute(
                    "INSERT INTO auth_users(github_id,legacy_owner_id) VALUES (%s,%s)", pair
                )
        with pytest.raises(psycopg.errors.RaiseException), conn.transaction():
            conn.execute("UPDATE auth_users SET legacy_owner_id='other' WHERE github_id=41")


def test_legacy_issuer_collision_requires_explicit_binding(empty):
    with empty.connect() as conn:
        conn.execute(FRESH.split(MIGRATION)[0] + "COMMIT;")
        conn.execute((DATABASE / "verify.sql").read_text().replace("ROLLBACK;", "COMMIT;"))
        conn.execute("UPDATE projects SET owner_id='github:41' WHERE owner_id='issuer:bob'")
        conn.execute(MIGRATION)
    with pytest.raises(Failure, match="cannot sign in"):
        empty.create_session(41, "first", b"a" * 32)


def test_concurrent_oauth_single_use_and_expiry(store):
    state, browser = b"s" * 32, b"b" * 32
    store.save_oauth(state, browser, "verifier")
    assert not store.consume_oauth(state, b"x" * 32)
    with ThreadPoolExecutor(max_workers=2) as threads:
        attempts = list(threads.map(lambda _: store.consume_oauth(state, browser), range(2)))
    assert attempts.count("verifier") == attempts.count(None) == 1
    store.save_oauth(state, browser, "expired")
    with store.connect() as conn:
        conn.execute("UPDATE oauth_states SET expires_at=now()")
    assert store.consume_oauth(state, browser) is None
    store.cleanup_auth()
    with store.connect() as conn:
        assert conn.execute("SELECT FROM oauth_states").fetchall() == []


def test_session_rotation_rename_disable_and_cleanup(store):
    previous, digest = b"x" * 32, b"y" * 32
    user = store.create_session(1, "alice", previous)
    renamed = store.create_session(1, "renamed", digest, previous)
    assert user["owner_id"] == renamed["owner_id"] == "github:1"
    assert store.session(previous) is None
    assert store.session(digest) == renamed
    with store.connect() as conn:
        conn.execute("UPDATE auth_users SET active=false")
    assert not store.session(digest)
    with pytest.raises(Failure):
        store.create_session(1, "alice", b"z" * 32)
    with store.connect() as conn:
        conn.execute("UPDATE auth_users SET active=true")
    assert not store.session(digest)
    store.cleanup_auth()
    with store.connect() as conn:
        assert conn.execute("SELECT FROM auth_sessions").fetchall() == []
