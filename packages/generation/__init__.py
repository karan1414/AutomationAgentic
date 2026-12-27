"""Playwright/TypeScript intelligence adapter. Each job passes context explicitly."""

import asyncio
import json
import re
from dataclasses import asdict
from pathlib import Path

from gherkin.errors import CompositeParserException
from gherkin.parser import Parser
from gherkin.pickles.compiler import Compiler
from pydantic import BaseModel, ConfigDict, Field

from packages.core import AnalysisResult, Evidence, Failure, Patch, Scenario, Snapshot
from packages.core.profiles import endpoints
from packages.core.safety import check_text, safe_path
from packages.core.test_policy import COVERAGE_REPAIR, RESTRICTIONS
from packages.hermes import Hermes, repository

from .browser import inspect_case


class Manual(BaseModel):
    steps: list[str]
    outcomes: list[str]
    missing: str = ""


class Changes(BaseModel):
    model_config = ConfigDict(extra="forbid")
    files: dict[str, str] = Field(min_length=1, max_length=30)
    reused: list[str]
    tests: list[str] = Field(min_length=1)
    mapping: dict[str, str] = Field(min_length=1)


def starter() -> dict[str, str]:
    root = Path(__file__).parent / "template"
    return {
        name: (root / name).read_text()
        for name in ("package.json", "package-lock.json", "playwright.config.ts", "tsconfig.json")
    }


def parse_cases(scenario: Scenario, model: Hermes) -> list[dict]:
    if scenario.input_type == "feature":
        try:
            doc = Parser().parse(scenario.input_text)
            pickles = Compiler().compile(dict(doc, uri="request.feature"))
        except (CompositeParserException, ValueError, KeyError, TypeError):
            raise Failure("needs_input", "Correct the feature syntax and resubmit.") from None
        cases = []
        for case in pickles:
            actions, expectations = [], []
            for step in case["steps"]:
                text = step["text"]
                if step.get("argument"):
                    text += " " + json.dumps(step["argument"])
                (expectations if step["type"] == "Outcome" else actions).append(text)
            cases.append({"name": case["name"], "steps": actions, "outcomes": expectations})
    elif scenario.input_type == "test_case" and scenario.filename:
        # Do not let model-based parsing silently drop a hosted batch outcome.
        parts = re.split(
            r"(?:^|(?<=\n)|(?<=\.)[ \t]+)[ \t]*(?:expected(?: result)?[ \t]*:[ \t]*|expect[ \t]+|then[ \t]+)",
            scenario.input_text, flags=re.I,
        )
        if len(parts) < 2 or any(not part.strip() for part in parts):
            raise Failure("needs_input", "Put the steps first, then list each outcome on its own Expected: line.")
        cases = [{"name": "Manual test", "steps": [line for line in parts[0].splitlines() if line.strip()],
                  "outcomes": [part.strip() for part in parts[1:]]}]
    elif scenario.input_type == "test_case":
        manual = model.ask(
            "Split the user's case into actions (including prerequisites) and expected outcomes. "
            "Each outcome must be a verbatim substring of the case. If unclear, set missing to a "
            "specific clarification request and use empty arrays. Never infer missing assertions.",
            {"input": scenario.input_text},
            Manual,
        )
        if manual.missing:
            raise Failure("needs_input", model.clean(manual.missing)[:250])
        if any(outcome not in scenario.input_text for outcome in manual.outcomes):
            raise Failure("needs_input", "State the expected result explicitly.")
        cases = [{"name": "Manual test", "steps": manual.steps, "outcomes": manual.outcomes}]
    else:
        raise Failure("needs_input", "Supply a feature or test case.")
    if not cases or any(
        not c["steps"]
        or not c["outcomes"]
        or not all(s.strip() for s in c["steps"] + c["outcomes"])
        for c in cases
    ):
        raise Failure("needs_input", "Include actions and an expected result for every scenario.")
    if len(cases) > 20:
        raise Failure("needs_input", "Split this request into groups of at most 20 cases.")
    return cases


class Agent:
    def __init__(self, project: dict, credentials: dict, *, model=None):
        self.project = project
        self.credentials = {
            k: v for k, v in credentials.items() if k in ("username", "password", "mcp_token")
        }
        self.model = model or Hermes(self.credentials)

    def analyse(self, snapshot: Snapshot) -> AnalysisResult:
        return repository.analyse(snapshot, self.model)

    def retrieve(self, snapshot: Snapshot, rules: str, scenario: Scenario) -> str:
        return repository.retrieve(snapshot, rules, scenario, self.model)

    def inspect(self, scenario: Scenario, candidates: str) -> Evidence:
        config = self.project.get("mcp_config") or {}
        registry = endpoints()
        profile = config.get("profile", "managed-playwright")
        if profile not in registry or (config.get("browser", "chromium") != "chromium"):
            raise Failure("mcp_unavailable", "Choose an available Playwright Chromium profile.")
        cases = parse_cases(scenario, self.model)
        evidence = Evidence([], [], [])
        for number, case in enumerate(cases, 1):
            actions = asyncio.run(
                inspect_case(
                    self.model,
                    self.project["staging_url"],
                    self.credentials,
                    case,
                    candidates,
                    registry[profile],
                )
            )
            prefix = f"Case {number}: " if len(cases) > 1 else ""
            evidence.steps.extend(prefix + text for text in case["steps"])
            evidence.locators.extend(prefix + text for text in actions)
            evidence.outcomes.extend(prefix + text for text in case["outcomes"])
        return evidence

    def generate(
        self,
        snapshot: Snapshot,
        rules: str,
        scenario: Scenario,
        candidates: str,
        evidence: Evidence,
        prior: Patch | None,
        diagnostics: str,
    ) -> Patch:
        new_suite = not (snapshot.root / "package.json").exists()
        setup = starter() if new_suite else {}
        data = {
            "rules": rules,
            "case": asdict(scenario),
            "current_code": candidates,
            "verified_steps": asdict(evidence),
            "prior": asdict(prior) if prior else None,
            "diagnostics": diagnostics,
            "provided_setup": list(setup),
        }
        if data["prior"]:
            data["prior"]["files"] = {k: v for k, v in prior.files.items() if k not in setup}
        repair_instruction = (
            "For this targeted coverage correction, replace only the rejected generated assertion "
            "using its original outcome ID and expected result. Keep every byte before and after "
            "that assertion, every other file, the title, mapping, and reused symbols unchanged. "
            if diagnostics.startswith(COVERAGE_REPAIR + ":") else
            "On repair, preserve all assertions and test title lines verbatim and change only the identified problem. "
        )
        changes = self.model.ask(
            "Generate a minimal Playwright Test TypeScript patch. Use the approved layout, "
            "imports, helpers and fixtures from current_code before adding code. Include full "
            "UTF-8 contents of changed files keyed by repo-relative paths, preserving prior tests. "
            "Use only verified locators and include meaningful expect assertions for the original "
            "outcomes, even if the page contradicts them. Never skip or weaken assertions. "
            "Use process.env.BASE_URL!, process.env.TEST_USERNAME!, process.env.TEST_PASSWORD! "
            "instead of credentials or literal URLs. Never write CI files, scripts, lockfiles or "
            "provided_setup; if supplied this is Playwright 1.56.1 with strict TypeScript. "
            "Return changed spec paths in tests, reused symbols in reused, and exactly one "
            "mapping key per verified_steps.outcomes string mapped to its literal test title. "
            "When verified_steps.coverage supplies an outcome ID, add a literal Playwright "
            "assertion for that outcome to its mapped test. For example: await expect("
            "page.getByRole('heading', { name: 'Dashboard', exact: true }), 'coverage:<id>').toBeVisible(). "
            "Use the exact supplied ID as the second expect argument. Use direct page.getByRole or "
            "page.getByText with exact:true for visibility outcomes, or an immutable page-object "
            "locator that directly resolves to the same literal Playwright call. For an explicit 'heading text is "
            "X' outcome only, assert the literal with toHaveText. Keep the assertion awaited, not in "
            "comments, helpers or unused code. "
            "Use distinct titles for separate outcomes. Place specs under tests/ unless the "
            "project uses a different test directory. Never mock the application or inject content. "
            "If case.filename is set, derive a unique spec filename and distinguish the test "
            "titles using that input filename; other files in its batch produce separate specs. "
            + repair_instruction
            + RESTRICTIONS,
            data,
            Changes,
        )
        if set(changes.mapping) != set(evidence.outcomes):
            raise Failure("verification_failed", "Not every expected result was mapped to a test.")
        for path, content in changes.files.items():
            safe_path(path)
            check_text(content, self.credentials.values())
            if not content.strip() or re.search(
                r"\[ref=e\d+\]|aria-ref=e\d+|\[REDACTED\]", content
            ):
                raise Failure("unsafe_change", "A generated file contained a temporary reference.")
        if any(
            test not in changes.files or not test.endswith((".spec.ts", ".test.ts"))
            for test in changes.tests
        ):
            raise Failure("verification_failed", "Generated specs are missing from the patch.")
        for path in setup:
            if (snapshot.root / path).exists():
                raise Failure(
                    "repo_changed", "Resolve the partial Playwright setup before generating."
                )
        return Patch({**changes.files, **setup}, changes.reused, changes.tests, changes.mapping)
