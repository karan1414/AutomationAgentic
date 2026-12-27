"""Shared, synchronous job interfaces. No credentials in result objects."""

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

COVERAGE_VERSION = 1


def outcome_markers(filename: str, outcomes: list[str]) -> dict[str, str]:
    return {
        outcome: "coverage:" + hashlib.sha256(json.dumps([filename, index]).encode()).hexdigest()[:24]
        for index, outcome in enumerate(outcomes)
    }


def review_digest(artifact: dict) -> str:
    """Identify the exact files, outcomes, and source version selected for review."""
    return hashlib.sha256(
        json.dumps(artifact, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


class Failure(Exception):
    def __init__(self, code: str, summary: str):
        super().__init__(summary)
        self.code = code
        self.summary = summary


@dataclass(frozen=True)
class Repo:
    github_repo_id: int
    repository_url: str
    base_branch: str


@dataclass(frozen=True)
class Snapshot:
    root: Path
    sha: str


@dataclass(frozen=True)
class RepositoryFindings:
    framework: str
    test_folders: list[str]
    reusable_helpers: list[str]
    conflicts: list[str]
    scan_coverage: str


@dataclass(frozen=True)
class AnalysisResult:
    proposed_rules: str
    findings: RepositoryFindings


@dataclass(frozen=True)
class Scenario:
    input_type: str
    input_text: str
    filename: str = ""


@dataclass(frozen=True)
class Evidence:
    steps: list[str]
    locators: list[str]
    outcomes: list[str]
    coverage: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Patch:
    files: dict[str, str]  # POSIX relative paths -> complete UTF-8 contents
    reused: list[str]
    tests: list[str]  # Playwright spec paths
    mapping: dict[str, str]  # expected outcome -> test title

    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.files, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class Report:
    decision: Literal["pass", "repair", "draft", "block", "fail"]
    digest: str
    summary: str
    diagnostics: str = ""
    executed: int = 0
    failed_titles: tuple[str, ...] = ()


@dataclass(frozen=True)
class Publication:
    commit_sha: str
    pr_url: str
    draft: bool


class Intelligence(Protocol):
    def analyse(self, snapshot: Snapshot) -> AnalysisResult: ...
    def retrieve(self, snapshot: Snapshot, rules: str, scenario: Scenario) -> str: ...
    def inspect(self, scenario: Scenario, candidates: str) -> Evidence: ...
    def generate(
        self,
        snapshot: Snapshot,
        rules: str,
        scenario: Scenario,
        candidates: str,
        evidence: Evidence,
        prior: Patch | None,
        diagnostics: str,
    ) -> Patch: ...


class Verifier(Protocol):
    def verify(self, snapshot: Snapshot, patch: Patch, evidence: Evidence) -> Report: ...


class Repository(Protocol):
    def checkout(self, repo: Repo, root: Path, sha: str | None) -> Snapshot: ...
    def recover(self, repo: Repo, job: dict, record: Callable[..., None]) -> Publication | None: ...
    def publish(
        self,
        repo: Repo,
        snapshot: Snapshot,
        job: dict,
        patch: Patch,
        report: Report,
        record: Callable[..., None],
    ) -> Publication: ...


class Vault(Protocol):
    def put(self, credentials: dict[str, str]) -> str: ...
    def get(self, ref: str) -> dict[str, str]: ...
    def delete(self, ref: str) -> None: ...


class JobStore(Protocol):
    def claim(self, job_id: str) -> dict | None: ...
    def renew(self, job: dict) -> bool: ...
    def update(self, job: dict, **fields) -> None: ...
    def finish(self, job: dict, status: str, **fields) -> None: ...
    def propose(self, job: dict, rules: str, findings: RepositoryFindings | None = None) -> None: ...
    def queued(self) -> list[str]: ...
    def record_batch(self, job: dict, results: list[dict]) -> None: ...
    def finish_batch(
        self, job: dict, results: list[dict], summary: str,
        artifact: dict | None, digest: str | None,
    ) -> None: ...
