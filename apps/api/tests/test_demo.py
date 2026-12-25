from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from apps.api.main import Settings, create_app
from packages.core.demo import OWNER

CONFIG = Settings("unused", "", "test-key", (), local_demo=True)
SESSION = "/api/v1/auth/session"


def test_demo_is_local_only_and_opt_in():
    with pytest.raises(ValueError, match="loopback"):
        replace(CONFIG, public_origin="https://host.example.org")
    with TestClient(create_app(replace(CONFIG, local_demo=False))) as api:
        assert api.get(SESSION).status_code == 401
    with TestClient(create_app(CONFIG)) as api:
        assert api.get(SESSION).status_code == 403


@pytest.mark.parametrize("origin", ["http://localhost:3030", "http://127.0.0.1:3030"])
def test_demo_opens_without_login_and_keeps_mutation_protection(origin):
    class Projects:
        def projects(self, owner, cursor):
            assert owner == OWNER
            return []

    with TestClient(create_app(CONFIG, store=Projects()), base_url=origin) as api:
        session = api.get(SESSION)
        assert session.json()["demo"] is True and "HttpOnly" in session.headers["set-cookie"]
        assert api.get(SESSION).json() == session.json()
        assert api.get("/api/v1/projects").json() == {"items": []}
        path = "/api/v1/projects"
        csrf = {"X-CSRF-Token": session.json()["csrf_token"]}
        assert api.post(path, headers={"Origin": origin}, json={}).status_code == 403
        assert (
            api.post(path, headers={**csrf, "Origin": "https://bad.test"}, json={}).status_code
            == 403
        )
        assert api.post(path, headers={**csrf, "Origin": origin}, json={}).status_code == 422


def test_demo_only_reads_the_selected_snapshot_and_never_publishes(tmp_path):
    import io
    import json
    import tarfile

    from packages.core import Failure, Report
    from packages.core.demo import DemoRepository

    data = dict(id=9, url="https://github.com/example/shop", branch="main", sha="a" * 40)
    (tmp_path / "repository.json").write_text(json.dumps(data))
    with tarfile.open(tmp_path / "source.tar.gz", "w:gz") as tar:
        entry = tarfile.TarInfo("repo/README.md")
        entry.size = 5
        tar.addfile(entry, io.BytesIO(b"hello"))
    demo = DemoRepository(tmp_path)
    repo = demo.verify(OWNER, 9, 9, "main")
    with pytest.raises(Failure, match="configured demo"):
        demo.verify(OWNER, 9, 10, "main")
    snapshot = demo.checkout(repo, tmp_path / "checkout")
    assert (snapshot.root / "README.md").read_text() == "hello"
    with pytest.raises(Failure, match="snapshot changed"):
        demo.checkout(repo, tmp_path / "changed", "b" * 40)
    result = {}
    with pytest.raises(Failure, match="publishing is off"):
        demo.publish(repo, snapshot, {}, None, Report("pass", "", "1 passed"), result.update)
    assert result == {"test_result": "passed"}
