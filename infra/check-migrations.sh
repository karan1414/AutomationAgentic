#!/bin/sh
# Exercise both first boot and a restored, populated pre-OAuth database. Never use
# the operator's DATABASE_URL, vault, Compose volumes, or an external service.
set -eu
export POSTGRES_USER=migration_owner POSTGRES_DB=fresh
POSTGRES_PASSWORD=$(openssl rand -hex 24)
DB_APP_PASSWORD=$(openssl rand -hex 24)
export POSTGRES_PASSWORD DB_APP_PASSWORD
db=$(docker run -d --rm -p 127.0.0.1::5432 \
    -e POSTGRES_USER -e POSTGRES_DB -e POSTGRES_PASSWORD -e DB_APP_PASSWORD \
    -v "$PWD/database:/opt/aa-database:ro" \
    -v "$PWD/database/schema.sql:/docker-entrypoint-initdb.d/01-schema.sql:ro" \
    -v "$PWD/infra/init-db.sh:/docker-entrypoint-initdb.d/02-access.sh:ro" \
    postgres:16-alpine)
trap 'docker stop "$db" >/dev/null' EXIT
for i in $(seq 1 60); do
    if docker exec "$db" pg_isready -h 127.0.0.1 -U migration_owner -d fresh >/dev/null; then
        break
    fi
    sleep 1
done

admin() {
    docker exec -i "$db" psql -X -q -v ON_ERROR_STOP=1 -U migration_owner "$@"
}

# The standalone bootstrap preserves the original schema before the migration marker.
grep -q '^-- 001_auth:' database/schema.sql
admin -d fresh -c 'CREATE DATABASE legacy'
admin -d fresh -c 'CREATE DATABASE restored'
{ sed '/^-- 001_auth:/,$d' database/schema.sql; echo 'COMMIT;'; } | admin -d legacy
sed 's/^ROLLBACK;/COMMIT;/' database/verify.sql | admin -d legacy
docker exec "$db" pg_dump -U migration_owner -Fc -f /tmp/history.dump legacy
docker exec "$db" pg_restore -U migration_owner --exit-on-error -d restored /tmp/history.dump
admin -d restored -f /opt/aa-database/migrate.sql
admin -d restored -v github_id=41 -v owner_id=issuer:alice -f /opt/aa-database/bind-owner.sql
# Reruns must not clobber owner bindings or history. Test the fresh path too.
for target in fresh restored; do
    admin -d "$target" -f /opt/aa-database/migrate.sql
done

# Access the disposable instance as the restricted deployment role, not as the
# schema owner used in isolated unit-test schemas.
export CHECK_PG_PORT="$(docker port "$db" 5432/tcp | cut -d: -f2)"
uv run python - <<'PY'
import os
from uuid import uuid4

from cryptography.fernet import Fernet

from packages.core import Repo
from packages.store import Store

os.environ["VAULT_KEY"] = Fernet.generate_key().decode()
for database in ("fresh", "restored"):
    store = Store(f"postgresql://automation_app:{os.environ['DB_APP_PASSWORD']}"
                  f"@127.0.0.1:{os.environ['CHECK_PG_PORT']}/{database}")
    with store.connect() as connection:
        assert connection.execute("SELECT current_user AS role").fetchone()["role"] == "automation_app"
        for table, column, permission in [
            ("auth_users", "legacy_owner_id", "INSERT"),
            ("auth_users", "active", "UPDATE"),
            ("projects", "owner_id", "UPDATE"),
            ("projects", "github_repo_id", "UPDATE"),
        ]:
            assert not connection.execute(
                "SELECT has_column_privilege(%s,%s,%s) AS allowed",
                (table, column, permission),
            ).fetchone()["allowed"]
    store.save_oauth(b"a"*32, b"b"*32, "verifier")
    assert store.consume_oauth(b"a"*32, b"b"*32) == "verifier"
    owner = store.create_session(41, "first", b"c"*32)["owner_id"]
    assert store.create_session(41, "renamed", b"d"*32, b"c"*32)["owner_id"] == owner
    assert store.session(b"c"*32) is None
    assert store.session(b"d"*32)["login"] == "renamed"
    store.save_setup(b"s"*32, b"d"*32)
    assert store.consume_setup(b"s"*32, b"d"*32)
    grant = dict(access_token="initial", refresh_token="refresh", expires_in=2,
                 refresh_token_expires_in=7200)
    store.save_grant(41, grant)
    assert store.user_token(owner, lambda _: {**grant, "access_token": "rotated",
                                               "expires_in": 3600}) == "rotated"
    if database == "fresh":
        assert owner == "github:41" and not store.projects(owner)
    else:
        assert owner == "issuer:alice"
        project, = store.projects(owner)
        pid = project["id"]
        assert project["active_version"] == 2 and not project["github_connected"]
        history = store.jobs(owner, pid)
        assert len(history) == 3
        assert any(job["status"] == "draft_pr" and job["framework_version"] == 1 for job in history)
        assert store.framework(owner, pid, 1)["approved_by"] == owner
        repo = Repo(1, project["repository_url"], project["base_branch"])
        assert store.reconnect(owner, pid, 77, repo, "new", "fixture-a") == "fixture-a"
        assert store.check_connection(owner, 77, 1, pid) == 41
        assert store.jobs(owner, pid) == history
        assert store.framework(owner, pid, 1)["approved_rules"] == "Reuse LoginPage.signIn"
    store.webhook(str(uuid4()), "github_app_authorization", {"action": "revoked", "sender": {"id": 41}})
    assert not any(p["github_connected"] for p in store.projects(owner))
    store.revoke_session(b"d"*32)
    store.cleanup_auth()
    print(f"{database}: runtime grants, identity and history checks passed")
PY
