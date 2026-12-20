import pytest

from packages.core import Evidence, Failure, Patch, Snapshot
from packages.verification import evaluate, preserve_assertions, validate

SPEC = "tests/sign-in.spec.ts"
ASSERT = "await expect(page.getByRole('heading')).toHaveText('Dashboard');"
EVIDENCE = Evidence(["Sign in"], ['getByRole("heading")'], ["Dashboard"])


def patch(text=ASSERT):
    return Patch({SPEC: text}, [], [SPEC], {"Dashboard": "login"})


@pytest.mark.parametrize(
    "text",
    [
        "test.skip('login',()=>{});" + ASSERT,
        "test.only('login',()=>{});" + ASSERT,
        "await page.setContent('<h1>Dashboard</h1>');" + ASSERT,
        "expect(true).toBe(true);",
        "await page.locator('#guessed').click();" + ASSERT,
        "await page.getByLabel('Unknown').click();" + ASSERT,
        "const password='hardcoded';" + ASSERT,
        "await page.route('/dashboard', fn);" + ASSERT,
        "const token = 'github_pat_123';" + ASSERT,
    ],
)
def test_unpublishable_code(tmp_path, text):
    with pytest.raises(Failure):
        validate(Snapshot(tmp_path, "a" * 40), patch(text), EVIDENCE)


def test_existing_test_protection(tmp_path):
    snap = Snapshot(tmp_path, "a" * 40)
    validate(snap, patch(), EVIDENCE)
    with pytest.raises(Failure):
        preserve_assertions(ASSERT, ASSERT.replace("Dashboard", "Error"))
    with pytest.raises(Failure):
        preserve_assertions("test('existing', async()=>{})", ASSERT)
    with pytest.raises(Failure):
        change = patch()
        change.files[".github/workflows/ci.yml"] = "x"
        validate(snap, change, EVIDENCE)
    with pytest.raises(Failure):
        change = patch()
        change.files["tests/extra.spec.ts"] = ASSERT
        validate(snap, change, EVIDENCE)


def test_counts_and_failing_assertion():
    def run(status, code=1):
        result = {
            "status": status,
            "error": {"message": "Error: expect(locator).toHaveText(expected)"},
        }
        test = {"expectedStatus": "passed", "results": [result]}
        spec = {"title": "login", "tests": [test]}
        return evaluate({"suites": [{"specs": [spec]}]}, ["login"], code)[0]

    assert run("skipped") == "fail"
    assert run("failed") == "draft"
    assert run("timedOut") == "fail"
    assert run("passed", 0) == "pass"
    assert run("passed", 1) != "pass"
    assert evaluate({}, ["missing"], 0)[0] != "pass"
