"""User authorization for discovery; narrowly scoped application identity for jobs."""

import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import jwt

from packages.core import Failure
from packages.github import GitHub, _slug
from packages.store import Store

PAGE_SIZE = 100


def denied():
    return Failure("access_denied", "Reconnect GitHub and check the selected repository grants.")


def _page(items, page, more):
    return {"items": items, **({"next_page": page + 1} if more else {})}


def _rows(client, path, key, page):
    data = client.request(path, params={"page": page, "per_page": PAGE_SIZE})
    if key:
        rows = data[key]
        more = page * PAGE_SIZE < data["total_count"]
    else:
        rows = data
        more = len(rows) == PAGE_SIZE
    return rows, more


def _find(client, path, key, ident):
    page = 1
    while True:
        rows, more = _rows(client, path, key, page)
        for row in rows:
            if row["id"] == ident:
                return row
        if not more or not rows:
            raise denied()
        page += 1


def _usable(installation):
    permissions = installation.get("permissions") or {}
    return (
        not installation.get("suspended_at")
        and permissions.get("contents") == "write"
        and permissions.get("pull_requests") == "write"
    )


def _repo_path(installation_id):
    return f"/user/installations/{installation_id}/repositories"


class GitHubApp:
    def __init__(self, store: Store, *, transport=None):
        self.store = store
        self.transport = transport

    def refresh(self, refresh_token):
        try:
            with httpx.Client(transport=self.transport, trust_env=False, timeout=15) as client:
                response = client.post(
                    "https://github.com/login/oauth/access_token",
                    headers={"Accept": "application/json"},
                    data={
                        "client_id": os.environ["GITHUB_CLIENT_ID"],
                        "client_secret": os.environ["GITHUB_CLIENT_SECRET"],
                        "grant_type": "refresh_token",
                        "refresh_token": refresh_token,
                    },
                )
                response.raise_for_status()
                data = response.json()
        except (httpx.HTTPError, ValueError, KeyError):
            raise Failure("unavailable", "Unable to refresh GitHub access.") from None
        if not isinstance(data, dict) or data.get("error") or not data.get("access_token"):
            raise denied()
        return data

    def _user(self, owner):
        return GitHub(self.store.user_token(owner, self.refresh), self.transport)

    def installations(self, owner, page=1):
        with self._user(owner) as user:
            rows, more = _rows(user, "/user/installations", "installations", page)
        items = []
        for row in rows:
            account = row["account"]
            login = account["login"]
            prefix = f"organizations/{login}/" if account["type"] == "Organization" else ""
            items.append(
                {
                    "id": row["id"],
                    "account": login,
                    "manage_url": f"https://github.com/{prefix}settings/installations/{row['id']}",
                }
            )
        return _page(items, page, more)

    def _installation(self, user, installation_id):
        row = _find(user, "/user/installations", "installations", installation_id)
        if not _usable(row):
            raise denied()
        return row

    def validate_installation(self, owner, installation_id):
        with self._user(owner) as user:
            self._installation(user, installation_id)

    def repositories(self, owner, installation_id, page=1):
        with self._user(owner) as user:
            self._installation(user, installation_id)
            rows, more = _rows(user, _repo_path(installation_id), "repositories", page)
        return _page(
            [
                {k: row[k] for k in ("id", "full_name", "default_branch")}
                for row in rows
                if not row.get("archived")
                and not row.get("disabled")
                and row.get("permissions", {}).get("push") is not False
            ],
            page,
            more,
        )

    def _writable(self, user, installation_id, repo_id):
        # Public repositories are readable outside an installation: prove membership
        # first, then check the intersection of the user's rights and the app's grant.
        installation = self._installation(user, installation_id)
        selected = _find(user, _repo_path(installation_id), "repositories", repo_id)
        slug = _slug("https://github.com/" + selected["full_name"])
        info = user.request(f"/repos/{slug}")
        if (
            info["id"] != repo_id
            or info["full_name"] != slug
            or info["owner"]["id"] != installation["account"]["id"]
            or info.get("permissions", {}).get("push") is not True
            or info.get("archived")
            or info.get("disabled")
        ):
            raise denied()
        return info

    def branches(self, owner, installation_id, github_repo_id, page=1):
        with self._user(owner) as user:
            info = self._writable(user, installation_id, github_repo_id)
            rows, more = _rows(user, f"/repos/{info['full_name']}/branches", None, page)
        return _page([{"name": row["name"]} for row in rows], page, more)

    def verify(self, owner, installation_id, github_repo_id, branch=None):
        with self._user(owner) as user:
            info = self._writable(user, installation_id, github_repo_id)
            return user.verify_branch(info, branch)

    def job_client(self, project, repo, *, write):
        owner = project["owner_id"]
        installation = project.get("installation_id")
        if not installation or os.getenv("GITHUB_APP_ENABLED") != "1":
            raise denied()
        github_id = self.store.check_connection(
            owner, installation, repo.github_repo_id, project["id"]
        )
        allowed = os.getenv("GITHUB_ALLOWED_USER_IDS", "").split(",")
        if str(github_id) not in {i.strip() for i in allowed}:
            raise denied()
        current = self.verify(owner, installation, repo.github_repo_id, repo.base_branch)
        if current != repo:
            raise Failure(
                "repo_changed", "Confirm the changed GitHub repository before continuing."
            )
        permissions = (
            {"contents": "write", "pull_requests": "write"} if write else {"contents": "read"}
        )
        try:
            key = Path(os.environ["GITHUB_PRIVATE_KEY_FILE"]).read_bytes()
            now = int(time.time())
            signed = jwt.encode(
                {"iat": now - 60, "exp": now + 480, "iss": os.environ["GITHUB_CLIENT_ID"]},
                key,
                algorithm="RS256",
            )
        except (KeyError, OSError, ValueError, TypeError, jwt.PyJWTError):
            raise Failure("unavailable", "Check the GitHub App signing configuration.") from None
        with GitHub(signed, self.transport) as issuer:
            token = issuer.request(
                f"/app/installations/{installation}/access_tokens",
                "POST",
                json={"repository_ids": [repo.github_repo_id], "permissions": permissions},
            )
        # Never use an unexpectedly broad or near-expiry credential. A job is
        # bounded to 30 minutes; each new stage/attempt gets a fresh one-hour token.
        try:
            expires = datetime.fromisoformat(token["expires_at"])
            rights = dict(token["permissions"])
            if rights.pop("metadata", "read") != "read":
                raise denied()
            if (
                expires <= datetime.now(UTC) + timedelta(minutes=30)
                or rights != permissions
                or [r["id"] for r in token["repositories"]] != [repo.github_repo_id]
            ):
                raise denied()
            return GitHub(token["token"], self.transport)
        except (KeyError, TypeError, ValueError):
            raise denied() from None


class InstallationRepository:
    """No tokens survive a stage, including replay after an interrupted publish."""

    def __init__(self, app, project):
        self.app = app
        self.project = project

    def checkout(self, repo, root, sha=None):
        with self.app.job_client(self.project, repo, write=False) as gh:
            return gh.checkout(repo, root, sha)

    def publish(self, repo, snapshot, job, patch, report, record):
        with self.app.job_client(self.project, repo, write=True) as gh:
            return gh.publish(repo, snapshot, job, patch, report, record)

    def recover(self, repo, job, record):
        with self.app.job_client(self.project, repo, write=True) as gh:
            return gh.recover(repo, job, record)
