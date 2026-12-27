"""The only code allowed to choose stages or authorise a publication."""

import logging
from contextlib import contextmanager
from dataclasses import asdict
from hmac import compare_digest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread

from packages.core import (
    COVERAGE_VERSION,
    Evidence,
    Failure,
    Intelligence,
    JobStore,
    Patch,
    Repo,
    Report,
    Repository,
    Scenario,
    Verifier,
    outcome_markers,
    review_digest,
)
from packages.core.safety import check_text
from packages.core.test_policy import COVERAGE_REPAIR
from packages.verification import preserve_assertions
from packages.verification.coverage import CoverageFailure, require_local_repair

from .batches import require_verified, verify_batch

log = logging.getLogger(__name__)
BLOCKED = {"needs_input", "access_denied", "repo_changed", "stale_base", "locator_unverified", "unsafe_change"}
FAILED = {
    "verification_failed",
    "publication_failed",
    "timeout",
    "mcp_unavailable",
    "internal_error",
}


@contextmanager
def heartbeat(store, job):
    stop = Event()

    def renew():
        while not stop.wait(15):
            try:
                if not store.renew(job):
                    break
            except Exception:
                log.warning("Lease renewal unavailable job=%s", job["id"])
                break

    thread = Thread(target=renew, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=2)


def workflow(
    store: JobStore,
    job: dict,
    github: Repository,
    agent: Intelligence,
    runner: Verifier,
    root: Path,
    secrets=(),
):
    def update(**fields):
        store.update(job, **fields)
        job.update(fields)

    def complete(pr):
        # Both outcomes publish drafts. Job status still describes verification.
        status = {"passed": "succeeded", "failed": "draft_pr"}.get(job.get("test_result"))
        if not status or pr.commit_sha != job.get("commit_sha") or pr.draft is not True:
            raise Failure("publication_failed", "Publication does not match recorded verification.")
        store.finish(job, status, stage="publish", pr_url=pr.pr_url)

    project = job["project"]
    repo = Repo(project["github_repo_id"], project["repository_url"], project["base_branch"])
    if job.get("publish_batch_id"):
        return complete(publish_reviewed(job, update, repo, github, root, secrets))
    if job.get("review_only"):
        return verify_batch(
            store, job, update, repo, github, agent, runner, root, secrets, verified_patch,
        )
    if project.get("github_access") == "token" and job["kind"] == "generation":
        raise Failure("access_denied", "Hosted jobs must use review-only batches.")
    if job.get("commit_sha"):
        update(stage="publish")
        pr = github.recover(repo, job, update)
        if pr:
            return complete(pr)
        if job.get("reconcile_only"):
            raise Failure("timeout", "No matching remote change found during recovery.")
        update(commit_sha=None, test_result=None, summary=None)

    update(stage="checkout")
    snapshot = github.checkout(repo, root, job.get("base_sha"))
    if job.get("base_sha") and job["base_sha"] != snapshot.sha:
        raise Failure("repo_changed", "Pinned snapshot unavailable.")
    update(base_sha=snapshot.sha)
    if job["kind"] == "analysis":
        update(stage="analyse")
        result = agent.analyse(snapshot)
        check_text(result.proposed_rules, secrets)
        for finding in asdict(result.findings).values():
            for item in finding if isinstance(finding, list) else [finding]:
                check_text(item, secrets)
        return store.propose(job, result.proposed_rules, result.findings)

    rules = job["rules"]
    if not rules or not job["framework_version"]:
        raise Failure("needs_input", "Approve a framework before generation.")
    scenario = Scenario(job["input_type"], job["input_text"])
    patch, _, report = verified_patch(job, update, snapshot, agent, runner, rules, scenario, secrets)
    update(stage="publish")
    complete(github.publish(repo, snapshot, job, patch, report, update))


def publish_reviewed(job, update, repo, github, root, secrets):
    saved = job.get("publication") or {}
    artifact = saved.get("artifact")
    if not artifact or not compare_digest(job["review_digest"], review_digest(artifact)):
        raise Failure("unsafe_change", "The reviewed artifact no longer matches this request.")
    if (
        saved["digest"] != job["review_digest"]
        or artifact["base_sha"] != job["base_sha"]
        or artifact["framework_version"] != job["framework_version"]
        or artifact["test_result"] != job["test_result"]
    ):
        raise Failure("unsafe_change", "The reviewed artifact no longer matches the verification.")
    if artifact.get("coverage_version") != COVERAGE_VERSION:
        if job.get("commit_sha"):
            remote_job = {**job, "id": job["publish_batch_id"], "lookup_only": True}
            existing = github.recover(repo, remote_job, update)
            if existing:
                return existing
        raise Failure("verification_failed", "Verify a new batch with current assertion checks before publishing.")
    mapping = {
        f"{result['name']}: {outcome}": title
        for result in artifact["results"] for outcome, title in result.get("mapping", {}).items()
    }
    patch = Patch(artifact["files"], artifact["reused"], artifact["tests"], mapping)
    for value in (*patch.files, *patch.files.values(), *mapping, *mapping.values(), *patch.reused, artifact["summary"]):
        check_text(value, secrets)
    report = Report(
        "pass" if artifact["test_result"] == "passed" else "draft",
        patch.digest(), artifact["summary"], executed=len(mapping),
    )
    remote_job = {
        **job, "id": job["publish_batch_id"], "reviewed": True, "summary": artifact["summary"],
    }
    if job.get("commit_sha"):
        existing = github.recover(repo, remote_job, update)
        if existing:
            return existing
        raise Failure("publication_failed", "Could not recover the recorded review branch.")
    snapshot = github.checkout(repo, root, job["base_sha"])
    return github.publish(repo, snapshot, remote_job, patch, report, update)


def verified_patch(job, update, snapshot, agent, runner, rules, scenario, secrets):
    check_text(scenario.input_text, secrets)
    check_text(rules, secrets)
    update(stage="retrieve")
    candidates = agent.retrieve(snapshot, rules, scenario)
    update(stage="inspect")
    evidence = agent.inspect(scenario, candidates)
    if scenario.filename:
        evidence = Evidence(
            evidence.steps, evidence.locators, evidence.outcomes,
            outcome_markers(scenario.filename, evidence.outcomes),
        )
    if not evidence.locators or not evidence.outcomes:
        raise Failure("locator_unverified", "No confirmed locator or expected result.")
    prior, diagnostics = None, ""
    coverage_attempted = False
    coverage_region = None
    while True:
        update(stage="generate")
        patch = agent.generate(snapshot, rules, scenario, candidates, evidence, prior, diagnostics)
        if coverage_region:
            require_local_repair(prior, patch, coverage_region)
            coverage_region = None
        elif prior:
            for name in prior.tests:
                preserve_assertions(prior.files[name], patch.files.get(name, ""), name, secrets)
        for text in (
            *patch.mapping, *patch.mapping.values(), *patch.reused, *patch.files, *patch.files.values()
        ):
            check_text(text, secrets)
        update(stage="verify")
        try:
            report = runner.verify(snapshot, patch, evidence)
        except CoverageFailure as exc:
            if coverage_attempted or not exc.region or job["repairs"] >= 2:
                raise
            check_text(exc.summary, secrets)
            update(repairs=job["repairs"] + 1)
            coverage_attempted = True
            coverage_region = exc.region
            prior, diagnostics = patch, f"{COVERAGE_REPAIR}:\n{exc.summary}"
            continue
        check_text(report.summary, secrets)
        if report.decision != "repair":
            break
        if job["repairs"] >= 2:
            raise Failure("verification_failed", "Repair limit reached. " + report.summary)
        update(repairs=job["repairs"] + 1)
        prior, diagnostics = patch, report.diagnostics
        check_text(diagnostics, secrets)
    require_verified(patch, evidence, report)
    return patch, evidence, report


def process(job_id, store, dependencies):
    job = store.claim(job_id)
    if not job:
        return
    project = job["project"]
    if job.get("review_only"):
        project = {**project, "batch_staging_ref": job["batch"]["staging_ref"]}
    if job.get("publish_batch_id"):
        project = {**project, "publish_reviewed_batch": True}
    secrets = ()
    with heartbeat(store, job):
        try:
            with (
                TemporaryDirectory(prefix="aa-job-") as root,
                dependencies(project) as components,
            ):
                github, agent, runner, secrets = components
                workflow(store, job, github, agent, runner, Path(root), secrets)
            return
        except Failure as exc:
            code = exc.code
            if code not in BLOCKED | FAILED:
                code = "publication_failed" if job["stage"] == "publish" else "internal_error"
            summary = exc.summary
            try:
                check_text(summary, secrets)
            except Failure:
                summary = "Sensitive diagnostic withheld."
        except Exception as exc:
            # Never log request bodies, credentials, prompt traces or signed URLs.
            log.error("Job %s stage=%s exception=%s", job_id, job["stage"], type(exc).__name__)
            code = "publication_failed" if job["stage"] == "publish" else "internal_error"
            summary = f"Unable to complete {job['stage']}. Check service health and configuration."
        if code == "publication_failed":
            summary += f" Inspect branch automation/{job.get('publish_batch_id') or job_id} before retrying."
        if job.get("publish_batch_id") and code == "access_denied":
            summary = (
                "Update GitHub access for this repository. The token needs Contents and Pull "
                "requests read/write permissions. Then retry creating the draft."
            )
        store.finish(
            job, "blocked" if code in BLOCKED else "failed", error_code=code, summary=summary[:2000]
        )
