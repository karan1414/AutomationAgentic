"""Validate an immutable candidate and run checks inside a private disposable container."""

import json
import re
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

from packages.core import Evidence, Failure, Patch, Report, Snapshot
from packages.core.safety import check_text, safe_path
from packages.runtime.sandbox import RUNNER, sandbox, upload

TEMPLATE = Path(__file__).parents[1] / "generation/template"
TEST_DIRS = {
    "test",
    "tests",
    "specs",
    "e2e",
    "pages",
    "pageobjects",
    "page-objects",
    "fixtures",
    "utils",
    "helpers",
    "automation",
    "features",
    "support",
    "steps",
    "integration",
    "playwright",
    "pom",
}
SKIP = re.compile(
    r"\b(?:test|it|describe)(?:\.describe)?\s*\.\s*(?:skip|only|fail|fixme)\b|@ts-(?:ignore|nocheck)|eslint-disable|\.catch\s*\("
)
ASSERT = re.compile(r"\bexpect\s*\(")


# Generated live E2E code must not manufacture the result under test.
FAKE = re.compile(
    r"\.(?:setContent|route|routeFromHAR|fulfill|addInitScript|evaluate|evaluateHandle)\s*\(|"
    r"\bexpect\s*\(\s*(?:true|false|[0-9]+|['\"])[^)]*\)\s*\."
)
TEST = re.compile(r"""\b(?:test|it)\s*\(\s*['"`]([^'"`]+)['"`]""")


# Extract literal locator arguments without executing generated TypeScript. Helpers
# already present in the repository are checked by the actual browser run.
LOCATOR = re.compile(
    r"""\b(getByRole|getByLabel|getByText|getByTestId|getByPlaceholder|locator)\s*\(\s*(['"`])([^'"\n`]*)\2"""
)
ROLE_NAME = re.compile(r"""^\s*,\s*\{\s*name\s*:\s*(['"`])([^'"\n`]*)\1""")


def selectors(text):
    for match in LOCATOR.finditer(text):
        kind, _, value = match.groups()
        name = ROLE_NAME.match(text[match.end() :]) if kind == "getByRole" else None
        yield kind, value, name[2] if name else None


def check_locators(original, candidate, evidence):
    known = set(selectors("\n".join(evidence.locators)))
    for kind, value, name in Counter(selectors(candidate)) - Counter(selectors(original)):
        # An unnamed role is still checked for strict uniqueness when the test runs.
        if not any(k == kind and v == value and (not name or name == n) for k, v, n in known):
            raise Failure("locator_unverified", "New locators must match a target observed by MCP.")


def preserve_assertions(previous, candidate):
    """Require the prior assertion lines and test titles to survive a repair."""
    old = Counter(line.strip() for line in previous.splitlines() if ASSERT.search(line))
    new = Counter(line.strip() for line in candidate.splitlines() if ASSERT.search(line))
    if old - new or Counter(TEST.findall(previous)) - Counter(TEST.findall(candidate)):
        raise Failure("unsafe_change", "A test or assertion was removed or changed.")


def validate(snapshot: Snapshot, patch: Patch, evidence: Evidence, secrets=()):
    if (
        not patch.files
        or not patch.tests
        or not evidence.outcomes
        or set(evidence.outcomes) != set(patch.mapping)
        or len(set(patch.mapping.values())) != len(evidence.outcomes)
    ):
        raise Failure("verification_failed", "Map every expected outcome to a distinct test.")
    if len(patch.files) > 32 or sum(len(t) for t in patch.files.values()) > 500000:
        raise Failure("unsafe_change", "Patch exceeds the review limits.")
    check_text(json.dumps([patch.reused, patch.mapping]), secrets)
    if set(patch.tests) != {n for n in patch.files if n.endswith((".spec.ts", ".test.ts"))}:
        raise Failure("unsafe_change", "Run all changed specs.")
    for name, text in patch.files.items():
        p = safe_path(name)
        check_text(text, secrets)
        original = snapshot.root / p
        if not original.resolve().is_relative_to(snapshot.root.resolve()) or original.is_symlink():
            raise Failure("unsafe_change", "File escapes the snapshot.")
        if name in {"package.json", "package-lock.json", "tsconfig.json", "playwright.config.ts"}:
            if text != (TEMPLATE / name).read_text() or original.exists():
                raise Failure("unsafe_change", "Only approved new-suite setup files can be added.")
            continue
        if (
            not re.fullmatch(r"[a-zA-Z0-9_./ -]+\.ts", name)
            or any(part.startswith(".") or part == "node_modules" for part in p.parts)
            or not (
                any(part.lower() in TEST_DIRS for part in p.parts[:-1])
                or name.endswith((".spec.ts", ".test.ts"))
            )
            or "\x00" in text
        ):
            raise Failure(
                "unsafe_change", "Changes must be limited to approved TypeScript test paths."
            )
        old = original.read_text() if original.exists() else ""
        if Counter(FAKE.findall(text)) - Counter(FAKE.findall(old)):
            raise Failure(
                "unsafe_change", "Live tests cannot mock the application or assert constants."
            )
        if Counter(SKIP.findall(text)) - Counter(SKIP.findall(old)):
            raise Failure("unsafe_change", "Skipping checks or removing assertions is not allowed.")
        preserve_assertions(old, text)
        check_locators(old, text, evidence)
    for name in patch.tests:
        if (
            not name.endswith((".spec.ts", ".test.ts"))
            or name not in patch.files
            or not ASSERT.search(patch.files[name])
        ):
            raise Failure("verification_failed", "Each selected spec needs a concrete assertion.")


# Inline the original Playwright settings but constrain the run to the pinned Chromium
# and gateway. Repo configuration is only evaluated *inside* the test container.
WRAPPER = """
const base = CONFIG;
const use = {
  ...(base.use || {}), browserName: 'chromium', baseURL: process.env.BASE_URL,
  proxy: {server: process.env.PLAYWRIGHT_PROXY},
  launchOptions: {executablePath:'/ms-playwright/chromium-1194/chrome-linux/chrome'},
  trace:'off', screenshot:'off', video:'off'
};
export default {...base, use, projects: undefined, workers:1, retries:0,
  forbidOnly:true, reporter:[['json',{outputFile:'/tmp/checks.json'}]]};
"""


def evaluate(data, titles, code):
    seen = {}

    def visit(suite):
        for spec in suite.get("specs", []):
            for test in spec.get("tests", []):
                seen.setdefault(spec["title"], []).append(test)
        for sub in suite.get("suites", []):
            visit(sub)

    visit(data)
    if data.get("errors") or not seen or any(len(seen.get(title, [])) != 1 for title in titles):
        return "repair", 0, "Requested test titles missing, duplicated or not collected."
    tests = [item for entries in seen.values() for item in entries]
    if any(
        t.get("expectedStatus") != "passed"
        or not t.get("results")
        or t["results"][-1]["status"] not in ("passed", "failed")
        for t in tests
    ):
        return "fail", 0, "Skipped, incomplete or timed-out tests."
    failed = [t for t in tests if t["results"][-1]["status"] == "failed"]
    if not code and not failed:
        return "pass", len(tests), f"{len(tests)} Playwright tests passed."
    if (
        code
        and failed
        and all(
            "expect("
            in re.sub(r"\x1b\[[0-9;]*m", "", t["results"][-1].get("error", {}).get("message", ""))
            for t in failed
        )
    ):
        return "draft", len(tests), f"{len(failed)} of {len(tests)} tests failed assertions."
    return (
        "repair",
        len(tests),
        "Playwright execution failed. Review actions and verified locators.",
    )


class Runner:
    def __init__(self, project, credentials):
        self.url = project["staging_url"]
        self.credentials = credentials

    def verify(self, snapshot, patch, evidence):
        secrets = [v for k, v in self.credentials.items() if k != "username"]
        validate(snapshot, patch, evidence, secrets)
        digest = patch.digest()

        def has(name):
            return name in patch.files or (snapshot.root / name).is_file()

        if not has("package-lock.json") or not has("package.json"):
            raise Failure("repo_changed", "This runner requires npm and a root package-lock.json.")
        configs = [
            f"playwright.config.{ext}"
            for ext in ("ts", "js", "mts", "mjs", "cts", "cjs")
            if has(f"playwright.config.{ext}")
        ]
        config = f"require('./{configs[0]}')" if configs else "{}"
        wrapper = WRAPPER.replace(
            "CONFIG", f"({config}.default ?? {config})" if configs else config
        )
        with sandbox(RUNNER, ["registry.npmjs.org"]) as box:
            box.load(snapshot.root, patch.files)
            if box.execute(
                ["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund", "--fetch-retries=1"]
            ):
                raise Failure(
                    "verification_failed",
                    "Dependency installation failed. Check the npm lockfile and registry.",
                )
            box.allow([])
            checks = []
            if has("tsconfig.json"):
                checks.append(["node_modules/.bin/tsc", "--noEmit"])
            manifest = json.loads(
                patch.files.get("package.json") or (snapshot.root / "package.json").read_text()
            )
            if "lint" in manifest.get("scripts", {}):
                checks.append(["npm", "run", "lint"])
            for cmd in checks:
                if box.execute(cmd):
                    errors = box.run(["head", "-c", "3000", "/tmp/aa-log"])
                    check_text(errors, secrets)
                    return Report("repair", digest, "Type or lint checks failed.", errors)
            box.allow([urlsplit(self.url).hostname])
            upload(box.container, {"repo/aa-run.config.ts": wrapper})
            env = {
                "BASE_URL": self.url,
                "TEST_USERNAME": self.credentials.get("username", ""),
                "TEST_PASSWORD": self.credentials.get("password", ""),
                "CI": "1",
            }

            def run():
                if box.execute(["rm", "-f", "/tmp/checks.json"]):
                    raise Failure("verification_failed", "Could not reset verification report.")
                code = box.execute(
                    [
                        "node_modules/.bin/playwright",
                        "test",
                        "--config=aa-run.config.ts",
                        *[re.escape(name) + "$" for name in patch.tests],
                    ],
                    env,
                )
                raw = box.run(["cat", "/tmp/checks.json"], limit=2_000_000)
                try:
                    result = json.loads(raw)
                except ValueError:
                    raise Failure(
                        "verification_failed", "Playwright did not produce a valid report."
                    ) from None
                return evaluate(result, patch.mapping.values(), code)

            decision, count, summary = run()
            if decision == "draft":
                if run() != (decision, count, summary):
                    return Report("fail", digest, "Failure was not reproducible.")
                summary += " Reproduced twice; review expected behaviour."
            return Report(decision, digest, summary, summary, count)
