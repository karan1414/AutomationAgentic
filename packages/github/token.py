"""Repository-bound personal-token access for the no-login local workspace."""

from packages.core import Failure, Repo


def verify_token(github, project):
    current = github.verify(project["repository_url"], project["base_branch"])
    if current.github_repo_id != project["github_repo_id"]:
        raise Failure("repo_changed", "The repository identity changed.")
    # Confirm PR read access too; only an actual write proves write permissions.
    github.request(
        "/repos/" + project["repository_url"].split("github.com/")[1] + "/pulls",
        params={"state": "open", "per_page": 1},
    )
    return current


class TokenRepository:
    def __init__(self, github, project):
        self.github = github
        self.project = project

    def check(self, repo):
        if verify_token(self.github, self.project) != repo:
            raise Failure("repo_changed", "The repository or branch changed.")

    def checkout(self, repo: Repo, root, sha=None):
        self.check(repo)
        return self.github.checkout(repo, root, sha)

    def recover(self, repo, job, record):
        self.check(repo)
        return self.github.recover(repo, job, record)

    def publish(self, repo, snapshot, job, patch, report, record):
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
