import pytest

from packages.core import Evidence, Failure, Patch, outcome_markers
from packages.verification.coverage import assertion_locations, require_executed

OUTCOME = "I should see the Dashboard heading"
MARKER = outcome_markers("login.feature", [OUTCOME])[OUTCOME]
EVIDENCE = Evidence([], [], [OUTCOME], {OUTCOME: MARKER})
SPEC = "tests/login.spec.ts"
ASSERTION = f"""await expect(page.getByRole('heading', {{ name: 'Dashboard', exact: true }}), '{MARKER}').toBeVisible();"""


def patch(assertion):
    return Patch(
        {SPEC: f"test('Login', async ({{ page }}) => {{\n{assertion}\n}});"},
        [],
        [SPEC],
        {OUTCOME: "Login"},
    )


@pytest.mark.parametrize("comma", ["", ","])
def test_live_multiline_heading_assertion(comma):
    text = f"""await expect(
    page.getByRole('heading', {{ name: 'Dashboard', exact: true }}),
    '{MARKER}'{comma}
  ).toBeVisible();"""
    assert MARKER in assertion_locations(patch(text), EVIDENCE)


@pytest.mark.parametrize(
    "text",
    [
        ASSERTION.replace("'Dashboard'", "'Sign in'"),
        ASSERTION.replace("'heading'", "'button'"),
        "// " + ASSERTION,
        "const decoy = `" + ASSERTION + "`;",
        ASSERTION.replace("await ", ""),
        ASSERTION.replace("toBeVisible()", "toHaveText('Dashboard')"),
    ],
)
def test_unrelated_or_unexecuted_source_is_not_matching_evidence(text):
    with pytest.raises(Failure, match="no matching literal assertion"):
        assertion_locations(patch(text), EVIDENCE)


def test_matching_assertion_must_run_in_the_mapped_test():
    expected = assertion_locations(patch(ASSERTION), EVIDENCE)
    with pytest.raises(Failure, match="did not execute"):
        require_executed(expected, [])
    with pytest.raises(Failure, match="did not execute"):
        require_executed(expected, [("Different test", MARKER, "/tmp/repo/" + SPEC, 2)])
    require_executed(expected, [("Login", MARKER, "/tmp/repo/" + SPEC, 2)])


@pytest.mark.parametrize(
    "member",
    [
        "get heading() { return this.page.getByRole('heading', {exact: true, name: 'Dashboard'}); }",
        "readonly heading = this.page.getByRole('heading', {exact: true, name: 'Dashboard'});",
    ],
)
@pytest.mark.parametrize("from_patch", [False, True])
def test_traces_relative_page_object_from_pinned_source_or_patch(tmp_path, member, from_patch):
    from packages.core import Snapshot

    path = "pages/dashboard.ts"
    source = f"export class Dashboard {{ constructor(private readonly page: Page) {{}} {member} }}"
    candidate = patch(f"""const dashboard = new Dashboard(page);
const heading = dashboard.heading;
await expect(heading, '{MARKER}').toBeVisible();""")
    candidate.files[SPEC] = (
        "import { Dashboard } from '../pages/dashboard';\n" + candidate.files[SPEC]
    )
    if from_patch:
        candidate.files[path] = source
    else:
        (tmp_path / "pages").mkdir()
        (tmp_path / path).write_text(source)
    assert MARKER in assertion_locations(candidate, EVIDENCE, Snapshot(tmp_path, "a" * 40))


def test_locator_alias_does_not_override_wrong_or_dynamic_heading():
    text = f"""const heading = page.getByRole('heading', {{name: 'Another heading', exact: true}});
await expect(heading, '{MARKER}').toBeVisible();"""
    with pytest.raises(Failure):
        assertion_locations(patch(text), EVIDENCE)
    assert MARKER in assertion_locations(
        patch(text.replace("Another heading", "Dashboard")), EVIDENCE
    )
    with pytest.raises(Failure):
        assertion_locations(patch(text.replace("'Another heading'", "getHeading()")), EVIDENCE)


def test_multiline_runtime_evidence_must_be_inside_the_assertion_span():
    assertion = ASSERTION.replace(").toBeVisible()", ")\n  .toBeVisible()")
    expected = assertion_locations(patch(assertion), EVIDENCE)
    for line in (2, 3):
        require_executed(expected, [("Login", MARKER, "/tmp/repo/" + SPEC, line)])
    with pytest.raises(Failure, match="did not execute"):
        require_executed(expected, [("Login", MARKER, "/tmp/repo/" + SPEC, 4)])


def test_wrong_page_object_reports_which_outcome_and_source_line():
    content = """class Dashboard {
  constructor(private readonly page: Page) {}
  get heading() { return this.page.getByRole('heading', {name: 'Login', exact: true}); }
}
"""
    candidate = patch(f"""const dashboard = new Dashboard(page);
await expect(dashboard.heading, '{MARKER}').toBeVisible();""")
    candidate.files[SPEC] = content + candidate.files[SPEC]
    with pytest.raises(Failure) as exc:
        assertion_locations(candidate, EVIDENCE)
    assert OUTCOME in exc.value.summary
    assert "File: tests/login.spec.ts\nLine: 7" in exc.value.summary
    assert "does not match" in exc.value.summary


@pytest.mark.parametrize("action", ["fix", "still_wrong", "edit_login"])
def test_worker_targets_only_the_rejected_assertion_once(tmp_path, action):
    from apps.worker.flow import verified_patch
    from packages.core import Report, Scenario, Snapshot

    job = {"repairs": 0}
    requests = []
    old = ASSERTION.replace("'Dashboard'", "'Sign in'")
    scenario = Scenario("feature", OUTCOME, "login.feature")

    class Agent:
        def retrieve(self, *args):
            return ""

        def inspect(self, *args):
            return Evidence([], ["heading locator"], [OUTCOME])

        def generate(self, snapshot, rules, scenario, candidates, evidence, prior, diagnostics):
            requests.append(diagnostics)
            if not prior or action == "still_wrong":
                return patch(old)
            result = patch(ASSERTION)
            if action == "edit_login":
                result.files[SPEC] = result.files[SPEC].replace(
                    "await expect", "login(); await expect"
                )
            return result

    class Verifier:
        def verify(self, snapshot, patch, evidence):
            assertion_locations(patch, evidence, snapshot)
            return Report("pass", patch.digest(), "Passed.", executed=1)

    def run():
        return verified_patch(
            job,
            lambda **fields: job.update(fields),
            Snapshot(tmp_path, "a" * 40),
            Agent(),
            Verifier(),
            "approved",
            scenario,
            (),
        )

    if action == "fix":
        assert run()[-1].decision == "pass"
    else:
        with pytest.raises(
            Failure,
            match="outside the rejected|replace only one"
            if action == "edit_login"
            else "no matching",
        ):
            run()
    assert job["repairs"] == 1 and len(requests) == 2
    assert "Targeted coverage correction" in requests[1] and OUTCOME in requests[1]
