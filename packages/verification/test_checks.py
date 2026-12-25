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


@pytest.mark.parametrize(
    "prefix",
    [
        "// Never use test.skip\n",
        "/* Avoid test.only and .catch() here */\n",
        'const note = "test.skip and .catch()";\n',
        "const note = `test.skip`;\n",
        "const expression = /test.skip/;\n",
        "if (!process.env.TEST_USERNAME || !process.env.TEST_PASSWORD) throw new Error('Missing credentials');\n",
    ],
)
def test_comments_literals_and_missing_credential_errors_are_allowed(tmp_path, prefix):
    validate(Snapshot(tmp_path, "a" * 40), patch(prefix + ASSERT), EVIDENCE)


@pytest.mark.parametrize(
    "statement",
    [
        "test.skip(!process.env.TEST_USERNAME, 'Missing credentials');",
        "test.only('name', () => {});",
        "test.fail();",
        "test.fixme();",
        "// @ts-ignore",
        "/* eslint-disable */",
        "Promise.resolve().catch(error => { throw error; });",
        "const text = `prefix ${test.skip()}`;",
        "test /* note */ . skip();",
    ],
)
def test_rejections_name_the_exact_source_line(tmp_path, statement):
    source = "// UTF-8: café 🔍\n\n" + statement + "\n" + ASSERT
    with pytest.raises(Failure) as error:
        validate(Snapshot(tmp_path, "a" * 40), patch(source), EVIDENCE)
    summary = error.value.summary
    assert error.value.code == "unsafe_change"
    assert f"File: {SPEC}" in summary and "Line: 3" in summary
    assert statement in summary and "Correction:" in summary


def test_diagnostic_redacts_secrets_and_survives_worker_filter(tmp_path):
    from packages.core.safety import check_text

    secret = "private-value-781"
    with pytest.raises(Failure) as error:
        validate(
            Snapshot(tmp_path, "a" * 40),
            patch(f"// note\nconst password = '{secret}';\n" + ASSERT),
            EVIDENCE,
            [secret],
        )
    assert secret not in error.value.summary and "REDACTED" in error.value.summary
    assert "Line: 2" in error.value.summary
    check_text(error.value.summary, [secret])


def test_removed_assertion_reports_original_line(tmp_path):
    with pytest.raises(Failure) as error:
        preserve_assertions("// header\n" + ASSERT, "", SPEC)
    assert "Original line: 2" in error.value.summary and ASSERT in error.value.summary
