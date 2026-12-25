"""The only code allowed to choose stages or authorise a publication."""

import json
import logging
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread

from packages.core import Failure, Intelligence, JobStore, Repo, Repository, Scenario, Verifier
from packages.core.safety import check_text
from packages.verification import preserve_assertions

log = logging.getLogger(__name__)
BLOCKED = {"needs_input", "access_denied", "repo_changed", "locator_unverified", "unsafe_change"}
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
        rules = agent.analyse(snapshot)
        check_text(rules, secrets)
        return store.propose(job, rules)

    rules = job["rules"]
    if not rules or not job["framework_version"]:
        raise Failure("needs_input", "Approve a framework before generation.")
    scenario = Scenario(job["input_type"], job["input_text"])
    check_text(scenario.input_text, secrets)
    check_text(rules, secrets)
    update(stage="retrieve")
    candidates = agent.retrieve(snapshot, rules, scenario)
    update(stage="inspect")
    evidence = agent.inspect(scenario, candidates)
    if not evidence.locators or not evidence.outcomes:
        raise Failure("locator_unverified", "No confirmed locator or expected result.")
    prior, diagnostics = None, ""
    while True:
        update(stage="generate")
        patch = agent.generate(snapshot, rules, scenario, candidates, evidence, prior, diagnostics)
        if prior:
            for name in prior.tests:
                preserve_assertions(prior.files[name], patch.files.get(name, ""), name, secrets)
        check_text(json.dumps([patch.mapping, patch.reused, list(patch.files)]), secrets)
        for text in patch.files.values():
            check_text(text, secrets)
        update(stage="verify")
        report = runner.verify(snapshot, patch, evidence)
        check_text(report.summary, secrets)
        if report.decision != "repair":
            break
        if job["repairs"] >= 2:
            raise Failure("verification_failed", "Repair limit reached. " + report.summary)
        update(repairs=job["repairs"] + 1)
        prior, diagnostics = patch, report.diagnostics
        check_text(diagnostics, secrets)
    if report.decision == "block":
        raise Failure("unsafe_change", report.summary)
    if (
        report.decision not in ("pass", "draft")
        or report.digest != patch.digest()
        or report.executed < len(evidence.outcomes)
    ):
        raise Failure("verification_failed", report.summary)
    update(stage="publish")
    complete(github.publish(repo, snapshot, job, patch, report, update))


def process(job_id, store, dependencies):
    job = store.claim(job_id)
    if not job:
        return
    secrets = ()
    with heartbeat(store, job):
        try:
            with (
                TemporaryDirectory(prefix="aa-job-") as root,
                dependencies(job["project"]) as components,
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
            summary += f" Inspect branch automation/{job_id} before retrying."
        store.finish(
            job, "blocked" if code in BLOCKED else "failed", error_code=code, summary=summary[:2000]
        )
