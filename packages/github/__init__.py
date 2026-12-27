"""GitHub.com adapter using immutable archives and Git data APIs, never a repo shell."""

import io
import re
import tarfile
from base64 import b64decode
from contextlib import closing, nullcontext
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from packages.core import Failure, Publication, Repo, Snapshot
from packages.core.safety import check_text, safe_path

URL = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)", re.ASCII)
SHA = re.compile("[0-9a-f]{40}")
LIMIT = 100 * 1024 * 1024


def _slug(url):
    match = URL.fullmatch(url)
    if not match or any(s in {".", ".."} for s in match[1].split("/")):
        raise Failure("invalid_input", "Use https://github.com/owner/repository.")
    return match[1]


def _branch(name):
    if (
        not isinstance(name, str)
        or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9./_-]{0,254}", name)
        or ".." in name
        or any(not p or p.startswith(".") or p.endswith((".", ".lock")) for p in name.split("/"))
    ):
        raise Failure("invalid_input", "Select a valid branch.")
    return quote(name, safe="")


def extract(data: bytes, root: Path):
    total = 0
    if root.is_symlink() or (root.exists() and (not root.is_dir() or any(root.iterdir()))):
        raise Failure("unsafe_change", "A clean snapshot directory is required.")
    root.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r|gz") as tar:
        for i, member in enumerate(tar):
            total += member.size
            if total > LIMIT or i > 50000:
                raise Failure(
                    "repo_changed", "Repository exceeds the 100 MiB or 50,000 entry limit."
                )
            if member.isdir():
                continue
            if not member.isfile() or "/" not in member.name:
                raise Failure("unsafe_change", "Repository contains links or non-regular files.")
            path = root / safe_path(member.name.split("/", 1)[1])
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as output:
                output.write(tar.extractfile(member).read())
            if member.mode & 0o111:
                path.chmod(0o755)


class GitHub:
    def __init__(self, token, transport=None, *, timeout=30):
        if (
            not token
            or not token.isascii()
            or not token.isprintable()
            or any(c.isspace() for c in token)
        ):
            raise Failure("access_denied", "Invalid GitHub credential.")
        self.client = httpx.Client(
            base_url="https://api.github.com",
            timeout=timeout,
            trust_env=False,
            headers={"Authorization": f"Bearer {token}"},
            transport=transport,
        )
        self.transport = transport

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.client.close()

    def request(self, path, method="GET", *, missing=False, **kwargs):
        try:
            response = self.client.request(method, path, **kwargs)
        except httpx.HTTPError:
            raise Failure(
                "unavailable", "GitHub did not respond. Check the job branch before retrying."
            ) from None
        if response.status_code == 404 and missing:
            return None
        if response.status_code == 429 or (
            response.status_code == 403 and response.headers.get("x-ratelimit-remaining") == "0"
        ):
            raise Failure("rate_limited", "GitHub rate limit reached.")
        if response.status_code in (401, 403, 404):
            raise Failure("access_denied", "Check GitHub authorization and repository permissions.")
        if response.status_code == 409:
            raise Failure("missing_base_commit", "Select a repository with a base commit.")
        if response.status_code in (301, 302, 307, 308):
            raise Failure("repo_changed", "Repository moved. Check the repository URL.")
        if not response.is_success:
            raise Failure("unavailable", "GitHub rejected the operation.")
        try:
            return response.json()
        except ValueError:
            raise Failure("unavailable", "Invalid GitHub response.") from None

    def verify(self, url, branch):
        slug = _slug(url)
        if branch is not None:
            _branch(branch)
        info = self.request(f"/repos/{slug}")
        if (
            info.get("archived")
            or info.get("disabled")
            or info.get("permissions", {}).get("push") is False
        ):
            raise Failure("access_denied", "Select a writable repository.")
        if info["full_name"].lower() != slug.lower():
            raise Failure("repo_changed", "Confirm the new repository name before connecting.")
        return self.verify_branch(info, branch)

    def verify_branch(self, info, branch):
        slug = _slug("https://github.com/" + info["full_name"])
        branch = branch or info.get("default_branch")
        if not branch:
            raise Failure("missing_base_commit", "Create the first commit before connecting.")
        selected = self.request(f"/repos/{slug}/branches/{_branch(branch)}", missing=True)
        if not selected or not SHA.fullmatch(selected.get("commit", {}).get("sha", "")):
            raise Failure("missing_base_commit", "Choose an existing branch with a base commit.")
        return Repo(info["id"], "https://github.com/" + info["full_name"], branch)

    def identity(self, repo):
        slug = _slug(repo.repository_url)
        path = "/repos/" + slug
        info = self.request(path)
        if info["id"] != repo.github_repo_id or info.get("full_name", "").lower() != slug.lower():
            raise Failure("repo_changed", "GitHub repository identity changed.")
        return path

    def checkout(self, repo, root, sha=None):
        path = self.identity(repo)
        sha = sha or self.request(f"{path}/branches/{_branch(repo.base_branch)}")["commit"]["sha"]
        if not SHA.fullmatch(sha):
            raise Failure("repo_changed", "Invalid base commit.")
        try:
            return self._archive(path, root, sha)
        except httpx.HTTPError:
            raise Failure("unavailable", "GitHub archive request failed.") from None
        except (tarfile.TarError, EOFError, FileExistsError, NotADirectoryError):
            raise Failure("unsafe_change", "Invalid repository archive.") from None

    def base_sha(self, repo):
        return self._base_sha(self.identity(repo), repo)

    def _base_sha(self, path, repo):
        selected = self.request(f"{path}/branches/{_branch(repo.base_branch)}", missing=True)
        sha = (selected or {}).get("commit", {}).get("sha", "")
        if not SHA.fullmatch(sha):
            raise Failure("repo_changed", "The base branch is no longer available.")
        return sha

    def _require_reviewed_base(self, path, repo, job):
        if job.get("reviewed") and self._base_sha(path, repo) != job["base_sha"]:
            raise Failure("stale_base", "The base branch moved. Verify a new batch before publishing.")

    def _file_entries(self, path, root_tree, names):
        trees = {}

        def entry_at(name):
            parts = safe_path(name).parts
            sha = root_tree
            for index, part in enumerate(parts):
                if sha not in trees:
                    data = self.request(f"{path}/git/trees/{sha}")
                    if data.get("truncated"):
                        raise Failure("review_unavailable", "GitHub truncated the source directory.")
                    trees[sha] = {item["path"]: item for item in data["tree"]}
                item = trees[sha].get(part)
                if not item:
                    return None
                if index == len(parts) - 1 and item["type"] == "blob" and item["mode"] in ("100644", "100755"):
                    return item
                if index < len(parts) - 1 and item["type"] == "tree":
                    sha = item["sha"]
                else:
                    raise Failure("review_unavailable", "A changed path is not a regular file.")
            return None

        return {name: entry_at(name) for name in names}

    def read_review_base(self, repo, sha, names, max_bytes):
        """Read the Git tree, not an archive that can omit or transform files."""
        path = self.identity(repo)
        if not SHA.fullmatch(sha):
            raise Failure("repo_changed", "Invalid verified base commit.")
        base = self.request(f"{path}/git/commits/{sha}")
        entries = self._file_entries(path, base["tree"]["sha"], names)
        originals = {}
        for name, entry in entries.items():
            if entry is None:
                continue
            max_bytes -= entry["size"]
            if max_bytes < 0:
                raise Failure("review_unavailable", "The source comparison is too large to review.")
            blob = self.request(f"{path}/git/blobs/{entry['sha']}")
            try:
                if blob["encoding"] != "base64":
                    raise ValueError("Unexpected encoding")
                data = b64decode("".join(blob["content"].split()), validate=True)
                if len(data) != entry["size"]:
                    raise ValueError("Unexpected size")
                originals[name] = data.decode("utf-8")
            except ValueError:
                raise Failure("review_unavailable", "The original file is not UTF-8 text.") from None
        return originals

    def _archive(self, path, root, sha):
        response = self.client.get(f"{path}/tarball/{sha}")
        location = response.headers.get("location", "")
        if (
            response.status_code != 302
            or urlsplit(location).netloc != "codeload.github.com"
            or not location.startswith("https://")
        ):
            raise Failure("access_denied", "Check read access to the repository archive.")
        # Avoid the client's INFO request log (signed URLs can contain tokens).
        # The fresh request carries neither API authorization nor cookies.
        download = httpx.Request(
            "GET", location, extensions={"timeout": httpx.Timeout(60).as_dict()}
        )
        transport = (
            nullcontext(self.transport) if self.transport else httpx.HTTPTransport(trust_env=False)
        )
        with transport as downloader, closing(downloader.handle_request(download)) as stream:
            if not stream.is_success:
                raise Failure("repo_changed", "Base snapshot unavailable.")
            data = bytearray()
            for chunk in stream.iter_bytes():
                data.extend(chunk)
                if len(data) > LIMIT:
                    raise Failure("repo_changed", "Repository archive exceeds 100 MiB.")
        extract(data, root)
        return Snapshot(root, sha)

    def recover(self, repo, job, record):
        path = self.identity(repo)
        branch = f"automation/{job['id']}"
        remote = self.request(f"{path}/git/ref/heads/{branch}", missing=True)
        if remote and remote["object"]["sha"] != job.get("commit_sha"):
            raise Failure("repo_changed", "Job branch changed. Inspect it before retrying.")
        if not job.get("commit_sha"):
            return None
        if job.get("lookup_only"):
            return self._pull(path, repo, job, record, create=False)
        if not remote and job.get("reviewed") and not job.get("reconcile_only"):
            existing = self._pull(path, repo, job, record, create=False)
            if existing:
                return existing
            self._push_ref(path, repo, job, record)
            return self._pull(path, repo, job, record)
        return self._pull(path, repo, job, record, create=bool(remote))

    def _pull(self, path, repo, job, record, create=True):
        branch = f"automation/{job['id']}"
        marker = f"<!-- automation-job:{job['id']} -->"
        owner = _slug(repo.repository_url).split("/")[0]
        params = {"state": "all", "head": f"{owner}:{branch}", "base": repo.base_branch}
        if job.get("test_result") not in ("passed", "failed") or not SHA.fullmatch(
            job["commit_sha"]
        ):
            raise Failure("unsafe_change", "Incomplete publication evidence.")

        def verified(pr):
            head = pr.get("head") or {}
            base = pr.get("base") or {}
            if (
                marker not in (pr.get("body") or "")
                or head.get("sha") != job["commit_sha"]
                or head.get("ref") != branch
                or (head.get("repo") or {}).get("id") != repo.github_repo_id
                or base.get("ref") != repo.base_branch
                or (base.get("repo") or {}).get("id") != repo.github_repo_id
                or pr.get("draft") is not True
                or not re.fullmatch(
                    re.escape(repo.repository_url) + r"/pull/[1-9][0-9]*", pr.get("html_url", "")
                )
            ):
                raise Failure("repo_changed", "PR does not match this verified change.")
            return Publication(job["commit_sha"], pr["html_url"], draft=True)

        for attempt in range(2):
            pulls = self.request(f"{path}/pulls", params=params)
            if pulls:
                if len(pulls) != 1:
                    raise Failure("repo_changed", "More than one PR matches this job branch.")
                return verified(pulls[0])
            if not create:
                return None
            if attempt:
                break
            self._require_reviewed_base(path, repo, job)
            record(stage="publish")
            body = f"{marker}\nFramework v{job['framework_version']} · {job['test_result']}\n\n{job['summary']}"
            try:
                pr = self.request(
                    f"{path}/pulls",
                    "POST",
                    json={
                        "title": f"Automated test: {str(job['id'])[:8]}",
                        "head": branch,
                        "base": repo.base_branch,
                        "body": body,
                        "draft": True,
                    },
                )
                return verified(pr)
            except Failure as exc:
                if exc.code != "unavailable":
                    raise
        raise Failure("publication_failed", f"Check branch {branch} before retrying.")

    def publish(self, repo, snapshot, job, patch, report, record):
        if (
            report.digest != patch.digest()
            or report.decision not in ("pass", "draft")
            or report.executed <= 0
            or not patch.files
            or job.get("reconcile_only")
            or not SHA.fullmatch(snapshot.sha)
            or snapshot.sha != job.get("base_sha")
        ):
            raise Failure("unsafe_change", "Missing matching test evidence.")
        tree = []
        for name, text in sorted(patch.files.items()):
            safe_path(name)
            check_text(name)
            check_text(text)
            if name.lower().startswith(".github/") or "\0" in text:
                raise Failure("unsafe_change", "Workflow and binary changes are not allowed.")
            original = snapshot.root / name
            mode = "100755" if original.is_file() and original.stat().st_mode & 0o111 else "100644"
            tree.append({"path": name, "mode": mode, "type": "blob", "content": text})
        summary = (
            f"{report.summary}\nExecuted: {report.executed}\nTests: {', '.join(patch.mapping.values())}"
            f"\nOutcomes: {', '.join(patch.mapping)}\nReused: {', '.join(patch.reused) or 'none'}"
        )[:4000]
        check_text(summary)
        previous = self.recover(repo, job, record)
        if previous:
            return previous
        path = self.identity(repo)
        self._require_reviewed_base(path, repo, job)
        base = self.request(f"{path}/git/commits/{snapshot.sha}")
        if job.get("reviewed"):
            entries = self._file_entries(path, base["tree"]["sha"], patch.files)
            for item in tree:
                original = entries[item["path"]]
                item["mode"] = original["mode"] if original else "100644"
        record(stage="publish")
        created = self.request(
            f"{path}/git/trees", "POST", json={"base_tree": base["tree"]["sha"], "tree": tree}
        )
        record(stage="publish")
        commit = self.request(
            f"{path}/git/commits",
            "POST",
            json={
                "message": f"Add automated coverage for {job['id']}",
                "tree": created["sha"],
                "parents": [snapshot.sha],
            },
        )
        test_result = "passed" if report.decision == "pass" else "failed"
        fields = {"commit_sha": commit["sha"], "test_result": test_result, "summary": summary}
        record(**fields)
        current = {**job, **fields}
        self._push_ref(path, repo, current, record)
        return self._pull(path, repo, current, record)

    def _push_ref(self, path, repo, job, record):
        branch = f"automation/{job['id']}"
        self._require_reviewed_base(path, repo, job)
        record(stage="publish")
        try:
            ref = self.request(
                f"{path}/git/refs",
                "POST",
                json={"ref": f"refs/heads/{branch}", "sha": job["commit_sha"]},
            )
            if ref.get("object", {}).get("sha") != job["commit_sha"]:
                raise Failure("repo_changed", "Unexpected branch commit; verify the branch.")
        except Failure:
            # Never retry creation blindly after a lost reply; only continue if the
            # stable ref now exists and points to the recorded commit.
            remote = self.request(f"{path}/git/ref/heads/{branch}", missing=True)
            if not remote or remote.get("object", {}).get("sha") != job["commit_sha"]:
                raise
