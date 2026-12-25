"""Git data API tests exercise recovery without any GitHub connection."""

import io
import json
import tarfile
from uuid import uuid4

import httpx
import pytest

from packages.core import Failure, Patch, Repo, Report, Snapshot
from packages.github import GitHub

ROOT = "/repos/example/tests"
REPO = Repo(42, "https://github.com/example/tests", "main")
SOURCE = "a" * 40
COMMIT = "c" * 40
SPEC = "tests/login.spec.ts"
PATCH = Patch(
    {SPEC: "test('account', () => {});"}, ["LoginPage.signIn"], [SPEC], {"Dashboard": "account"}
)
PASS = Report("pass", PATCH.digest(), "Checks passed", executed=1)


def archive(name="source/tests/login.spec.ts", link=False):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        item = tarfile.TarInfo(name)
        if link:
            item.type = tarfile.SYMTYPE
            item.linkname = "../.env"
        item.size = 3
        tar.addfile(item, io.BytesIO(b"abc"))
    return data.getvalue()


class FakeRemote:
    def __init__(self):
        self.info = {
            "id": 42,
            "default_branch": "main",
            "full_name": "example/tests",
            "permissions": {"push": True},
        }
        self.job = {"id": str(uuid4()), "framework_version": 3, "base_sha": SOURCE}
        self.branch = "automation/" + self.job["id"]
        self.pr = None
        self.remote = None
        self.writes = []
        self.drop = set()
        self.location = "https://codeload.github.com/example/tests/legacy.tar.gz/" + SOURCE
        self.archive = archive()

    def __call__(self, request):
        path = request.url.path
        if request.url.host == "codeload.github.com":
            assert "authorization" not in request.headers
            return httpx.Response(200, content=self.archive)
        assert request.url.host == "api.github.com"
        assert request.headers["authorization"] == "Bearer synthetic"
        if path == "/user":
            return httpx.Response(200, json={"login": "alice"})
        assert path.startswith(ROOT)
        path = path[len(ROOT) :]
        if request.method == "GET":
            if path == "":
                return httpx.Response(200, json=self.info)
            if path == "/branches/main":
                return httpx.Response(200, json={"commit": {"sha": SOURCE}})
            if path.startswith("/branches/"):
                return httpx.Response(404)
            if path == "/tarball/" + SOURCE:
                return httpx.Response(302, headers={"location": self.location})
            if path == "/git/commits/" + SOURCE:
                return httpx.Response(200, json={"tree": {"sha": "b" * 40}})
            if path == "/git/ref/heads/" + self.branch:
                if not self.remote:
                    return httpx.Response(404)
                return httpx.Response(200, json={"object": {"sha": self.remote}})
            if path == "/pulls":
                assert dict(request.url.params) == {
                    "state": "all",
                    "base": "main",
                    "head": "example:" + self.branch,
                }
                return httpx.Response(200, json=[self.pr] if self.pr else [])
            raise AssertionError(path)

        assert request.method == "POST"
        self.writes.append(path)
        body = json.loads(request.content)
        if path == "/git/trees":
            assert body["base_tree"] == "b" * 40
            assert body["tree"] == [
                {"path": SPEC, "mode": "100644", "type": "blob", "content": PATCH.files[SPEC]}
            ]
            return httpx.Response(201, json={"sha": "d" * 40})
        if path == "/git/commits":
            assert body["parents"] == [SOURCE] and body["tree"] == "d" * 40
            return httpx.Response(201, json={"sha": COMMIT})
        if path == "/git/refs":
            assert self.remote is None
            assert self.job["commit_sha"] == body["sha"] == COMMIT
            assert body["ref"] == "refs/heads/" + self.branch
            self.remote = COMMIT
            result = {"object": {"sha": COMMIT}}
        elif path == "/pulls":
            assert self.pr is None
            assert self.remote == COMMIT
            assert body["head"] == self.branch and body["base"] == "main"
            assert "LoginPage.signIn" in body["body"] and "Framework v3" in body["body"]
            self.pr = result = {
                "html_url": REPO.repository_url + "/pull/7",
                "state": "open",
                "body": body["body"],
                "draft": body["draft"],
                "head": {"ref": self.branch, "repo": {"id": 42}, "sha": COMMIT},
                "base": {"ref": "main", "repo": {"id": 42}},
            }
        else:
            raise AssertionError(path)
        if path in self.drop:
            raise httpx.ReadTimeout("connection lost")
        return httpx.Response(201, json=result)


@pytest.fixture
def adapter():
    remote = FakeRemote()
    with GitHub("synthetic", transport=httpx.MockTransport(remote)) as gh:
        yield gh, remote


@pytest.mark.parametrize(
    ("status", "code"),
    [(401, "access_denied"), (301, "repo_changed"), (429, "rate_limited"), (503, "unavailable")],
)
def test_verify_access_errors(status, code):
    with (
        GitHub("synthetic", httpx.MockTransport(lambda req: httpx.Response(status))) as gh,
        pytest.raises(Failure) as error,
    ):
        gh.verify(REPO.repository_url, None)
    assert error.value.code == code


def test_repository_identity_and_branch(adapter, tmp_path):
    gh, remote = adapter
    assert gh.verify(REPO.repository_url, None) == REPO
    for branch in ("../bad", "bad..ref", "--option", "bad/.hidden", ".", ""):
        with pytest.raises(Failure) as error:
            gh.verify(REPO.repository_url, branch)
        assert error.value.code == "invalid_input"
    with pytest.raises(Failure) as error:
        gh.verify(REPO.repository_url, "missing")
    assert error.value.code == "missing_base_commit"
    remote.info["full_name"] = "renamed/tests"
    with pytest.raises(Failure) as error:
        gh.verify(REPO.repository_url, None)
    assert error.value.code == "repo_changed"
    remote.info.update(id=87, full_name="example/tests")
    with pytest.raises(Failure) as error:
        gh.checkout(REPO, tmp_path)
    assert error.value.code == "repo_changed" and not remote.writes


def test_archive_safety(adapter, tmp_path):
    gh, remote = adapter
    snapshot = gh.checkout(REPO, tmp_path / "clean")
    assert snapshot.sha == SOURCE
    assert (snapshot.root / SPEC).read_text() == "abc"
    for name, link in (
        ("root/../outside", False),
        ("root/.git/config", False),
        ("root/name", True),
    ):
        remote.archive = archive(name, link)
        with pytest.raises(Failure) as error:
            gh.checkout(REPO, tmp_path / uuid4().hex, SOURCE)
        assert error.value.code == "unsafe_change"
    remote.location = "https://codeload.github.com.invalid/file"
    with pytest.raises(Failure):
        gh.checkout(REPO, tmp_path / "blocked")
    assert not (tmp_path / "outside").exists()


@pytest.mark.parametrize("decision", ["pass", "draft"])
def test_recover_lost_responses_and_closed_pr(adapter, tmp_path, decision):
    gh, remote = adapter
    report = Report(decision, PATCH.digest(), "2 checks ran", executed=1)
    remote.drop = {"/git/refs", "/pulls"}
    result = gh.publish(
        REPO, Snapshot(tmp_path, SOURCE), remote.job, PATCH, report, remote.job.update
    )
    assert result.draft is True
    assert remote.job["test_result"] == ("passed" if decision == "pass" else "failed")
    assert result.pr_url == REPO.repository_url + "/pull/7"
    remote.pr["state"] = "closed"
    remote.remote = None
    assert gh.recover(REPO, remote.job, remote.job.update) == result
    assert (
        gh.publish(REPO, Snapshot(tmp_path, SOURCE), remote.job, PATCH, report, remote.job.update)
        == result
    )
    assert remote.writes == ["/git/trees", "/git/commits", "/git/refs", "/pulls"]
    remote.pr["draft"] = False
    with pytest.raises(Failure) as error:
        gh.recover(REPO, remote.job, remote.job.update)
    assert error.value.code == "repo_changed"
    assert remote.writes.count("/pulls") == 1
    remote.pr["draft"] = True
    remote.pr["head"]["ref"] = "feature/unrelated"
    with pytest.raises(Failure) as error:
        gh.recover(REPO, remote.job, remote.job.update)
    assert error.value.code == "repo_changed"


def test_recover_branch_only(adapter):
    gh, remote = adapter
    remote.remote = COMMIT
    remote.job.update(commit_sha=COMMIT, test_result="passed", summary="LoginPage.signIn")
    assert gh.recover(REPO, remote.job, remote.job.update).commit_sha == COMMIT
    assert remote.writes == ["/pulls"]
    remote.remote = "f" * 40
    with pytest.raises(Failure) as error:
        gh.recover(REPO, remote.job, remote.job.update)
    assert error.value.code == "repo_changed"


def test_never_publish_unverified_or_unsafe_patch(adapter, tmp_path):
    gh, remote = adapter
    for name in ("../x", ".github/workflows/x.yml", ".git/config"):
        bad = Patch({name: "ok"}, [], [name], {})
        with pytest.raises(Failure):
            gh.publish(
                REPO,
                Snapshot(tmp_path, SOURCE),
                remote.job,
                bad,
                Report("pass", bad.digest(), "ok", executed=1),
                remote.job.update,
            )
    for report in (
        Report("pass", "wrong", "ok", executed=1),
        Report("repair", PATCH.digest(), "bad", executed=1),
        Report("pass", PATCH.digest(), "none"),
    ):
        with pytest.raises(Failure):
            gh.publish(
                REPO, Snapshot(tmp_path, SOURCE), remote.job, PATCH, report, remote.job.update
            )
    with pytest.raises(Failure):
        gh.publish(REPO, Snapshot(tmp_path, "f" * 40), remote.job, PATCH, PASS, remote.job.update)
    assert not remote.writes
