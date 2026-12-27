"""Repository-bound personal-token access."""

from packages.core import Failure, Repo


def verify_token(github, project):
    current = github.verify(project["repository_url"], project["base_branch"])
    if current.github_repo_id != project["github_repo_id"]:
        raise Failure("repo_changed", "The repository identity changed.")
    verify_pr_access(github, current)
    return current


def verify_pr_access(github, repo):
    # Confirm PR read access too; only an actual write proves write permissions.
    github.request(
        "/repos/" + repo.repository_url.removeprefix("https://github.com/") + "/pulls",
        params={"state": "open", "per_page": 1},
    )


class TokenRepository:
    def __init__(self, github, project, *, writes_enabled=True):
        self.writes_enabled = writes_enabled
        self.github = github
        self.project = project

    def check(self, repo):
        if verify_token(self.github, self.project) != repo:
            raise Failure("repo_changed", "The repository or branch changed.")

    def checkout(self, repo: Repo, root, sha=None):
        self.check(repo)
        return self.github.checkout(repo, root, sha)

    def recover(self, repo, job, record):
        self.require_writes()
        self.check(repo)
        return self.github.recover(repo, job, record)

    def require_writes(self):
        if not self.writes_enabled:
            raise Failure("access_denied", "Hosted publishing requires the review workflow.")

    def publish(self, repo, snapshot, job, patch, report, record):
        self.require_writes()
        self.check(repo)
        try:
            return self.github.publish(repo, snapshot, job, patch, report, record)
        except Failure as exc:
            if exc.code == "access_denied":
                raise Failure(
                    "access_denied",
                    "Update GitHub access: Contents and Pull requests need read and write. "
                    "Check token expiry and repository selection, then submit a new run.",
                ) from None
            raise
