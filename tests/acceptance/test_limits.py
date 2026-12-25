from uuid import uuid4

import pytest

from apps.api.tests import test_api
from packages.core import Failure, Repo

store = test_api.store


@pytest.mark.parametrize("cap", ["JOBS_PER_MINUTE", "MAX_ACTIVE_JOBS", "DAILY_JOB_UNITS"])
def test_quota_across_projects_does_not_block_replay_or_another_owner(store, monkeypatch, cap):
    monkeypatch.setenv(cap, "1")

    def project(user, repo_id):
        return store.create_project(
            user,
            uuid4(),
            bytes(32),
            {**test_api.SAMPLE, "mcp_config": {"profile": "managed-playwright"}},
            Repo(repo_id, "https://github.com/example/test", "main"),
            str(uuid4()),
        )[0]

    first = project("one", 1)
    second = project("one", 2)
    other = project("two", 1)
    key = uuid4()

    def submit(owner, pid):
        return store.submit(owner, pid, key, bytes(32), {"kind": "analysis"})["id"]

    original = submit("one", first)
    assert submit("one", first) == original
    with pytest.raises(Failure) as err:
        submit("one", second)
    assert err.value.code == "rate_limited"
    assert submit("two", other) != original
