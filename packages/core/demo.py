"""Read-only repository snapshot for the single local demo workspace."""

import json
from pathlib import Path

from packages.core import Failure, Repo, Snapshot
from packages.github import extract

OWNER = "demo:local"
ROOT = Path("/run/aa-demo")


class DemoRepository:
    def __init__(self, root=ROOT):
        self.root = root
        try:
            data = json.loads((root / "repository.json").read_text())
            self.repo = Repo(data["id"], data["url"], data["branch"])
            self.sha = data["sha"]
        except (OSError, ValueError, KeyError) as exc:
            raise Failure("unavailable", "Prepare a local demo snapshot first.") from exc

    # The repository ID is also the local picker key, not a GitHub grant.
    def installations(self, owner, page):
        return {"items": [{"id": self.repo.github_repo_id, "account": "Local snapshot"}]}

    def repositories(self, owner, installation_id, page):
        repo = self.verify(owner, installation_id, self.repo.github_repo_id, self.repo.base_branch)
        item = {
            "id": repo.github_repo_id,
            "full_name": repo.repository_url.removeprefix("https://github.com/"),
            "default_branch": repo.base_branch,
        }
        return {"items": [item]}

    def branches(self, owner, installation_id, github_repo_id, page):
        repo = self.verify(owner, installation_id, github_repo_id, self.repo.base_branch)
        return {"items": [{"name": repo.base_branch}]}

    def verify(self, owner, installation_id, github_repo_id, branch):
        if (
            owner != OWNER
            or installation_id != self.repo.github_repo_id
            or github_repo_id != self.repo.github_repo_id
            or branch != self.repo.base_branch
        ):
            raise Failure("access_denied", "Only the configured demo repository is available.")
        return self.repo

    def checkout(self, repo, root, sha=None):
        if repo != self.repo or (sha and sha != self.sha):
            raise Failure("repo_changed", "The local demo snapshot changed.")
        extract((self.root / "source.tar.gz").read_bytes(), root)
        return Snapshot(root, self.sha)

    def publish(self, repo, snapshot, job, patch, report, record):
        # Never fabricate a GitHub URL or send a demo run to the live publisher.
        record(test_result="passed" if report.decision == "pass" else "failed")
        raise Failure("needs_input", f"{report.summary} Local demo: GitHub publishing is off.")

    def recover(self, repo, job, record):
        raise Failure("access_denied", "Local demos cannot recover GitHub publications.")
