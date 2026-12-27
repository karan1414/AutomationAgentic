"""Review-only verification. No remote write path is available here."""

from packages.core import COVERAGE_VERSION, Evidence, Failure, Patch, Scenario, review_digest
from packages.core.safety import check_text


def require_verified(patch, evidence, report):
    if report.decision == "block":
        raise Failure("unsafe_change", report.summary)
    if (
        report.decision not in ("pass", "draft")
        or report.digest != patch.digest()
        or report.executed < len(evidence.outcomes)
    ):
        raise Failure("verification_failed", report.summary)


def safe_summary(exc, secrets):
    try:
        check_text(exc.summary, secrets)
    except Failure:
        return "Sensitive diagnostic withheld."
    return exc.summary[:2000]


def verify_batch(store, job, update, repo, github, agent, runner, root, secrets, verify_file):
    update(stage="checkout")
    snapshot = github.checkout(repo, root, job["base_sha"])
    if job["base_sha"] and job["base_sha"] != snapshot.sha:
        raise Failure("repo_changed", "Pinned snapshot unavailable.")
    update(base_sha=snapshot.sha)
    inputs = job["batch"]["inputs"]
    results = [{"name": item["name"], "status": "pending"} for item in inputs]
    candidates = []
    for index, item in enumerate(inputs):
        results[index]["status"] = "running"
        store.record_batch(job, results)
        try:
            scenario = Scenario(item["input_type"], item["text"], filename=item["name"])
            patch, evidence, report = verify_file(
                job,
                update,
                snapshot,
                agent,
                runner,
                job["rules"],
                scenario,
                secrets,
            )
        except Failure as exc:
            results[index].update(status="blocked", summary=safe_summary(exc, secrets))
        else:
            candidates.append((item["name"], patch, evidence, report))
            results[index].update(
                status="passed" if report.decision == "pass" else "reproducible_failure",
                summary=report.summary,
                mapping=patch.mapping,
            )
        store.record_batch(job, results)

    if len(candidates) != len(inputs):
        return store.finish_batch(
            job,
            results,
            "At least one file could not be verified. The entire batch is blocked.",
            None,
            None,
        )

    try:
        patch, evidence = combine(candidates)
        update(stage="verify")
        report = runner.verify(snapshot, patch, evidence)
        check_text(report.summary, secrets)
        require_verified(patch, evidence, report)
        expected_failures = sorted(
            {title for _, _, _, r in candidates for title in r.failed_titles}
        )
        if sorted(set(report.failed_titles)) != expected_failures or (
            report.decision == "draft"
        ) != any(r.decision == "draft" for _, _, _, r in candidates):
            raise Failure(
                "verification_failed", "Test outcomes changed when the patches ran together."
            )
    except Failure as exc:
        return store.finish_batch(
            job, results, "Combined verification: " + safe_summary(exc, secrets), None, None
        )

    artifact = {
        "coverage_version": COVERAGE_VERSION,
        "base_sha": snapshot.sha,
        "framework_version": job["framework_version"],
        "files": patch.files,
        "tests": sorted(set(patch.tests)),
        "reused": sorted(set(patch.reused)),
        "results": results,
        "summary": report.summary,
        "test_result": "passed" if report.decision == "pass" else "failed",
    }
    return store.finish_batch(job, results, report.summary, artifact, review_digest(artifact))


def combine(candidates):
    combined = Patch({}, [], [], {})
    evidence = Evidence([], [], [])
    authors = {}
    titles = {}
    for name, patch, observed, _ in candidates:
        for path, content in patch.files.items():
            if path in combined.files and combined.files[path] != content:
                raise Failure(
                    "verification_failed",
                    f"{authors[path]} and {name} both changed {path} differently.",
                )
            combined.files[path] = content
            authors.setdefault(path, name)
        for outcome, title in patch.mapping.items():
            if title in titles:
                raise Failure(
                    "verification_failed",
                    f"{titles[title]} and {name} generated the same test title.",
                )
            titles[title] = name
            combined.mapping[f"{name}: {outcome}"] = title
        combined.tests.extend(path for path in patch.tests if path not in combined.tests)
        combined.reused.extend(patch.reused)
        evidence.locators.extend(observed.locators)
        evidence.outcomes.extend(f"{name}: {outcome}" for outcome in observed.outcomes)
        evidence.coverage.update({
            f"{name}: {outcome}": marker for outcome, marker in observed.coverage.items()
        })
    return combined, evidence
