"""One execution policy for framework proposals, generated tests and validation."""

import re

MODIFIERS = ("skip", "only", "fail", "fixme")
DISABLED_CHECKS = re.compile(
    r"\b(?:test|it|describe)(?:\.describe)?\s*\.\s*(?:" + "|".join(MODIFIERS) + r")\b|\.catch\s*\("
)
SUPPRESSIONS = re.compile(r"@ts-(?:ignore|nocheck)|eslint-disable")
COVERAGE_REPAIR = "Targeted coverage correction"

RESTRICTIONS = """Required execution restrictions (override conflicting project recommendations):
- If credentials are missing, throw a clear error. Never skip the test.
- Never add test/it/describe modifiers skip, only, fail or fixme, including conditional forms.
- Never remove or weaken existing assertions or change existing test titles during repair.
- Never suppress checks with @ts-ignore, @ts-nocheck or eslint-disable.
- Never add .catch(...) handlers to generated tests; let unexpected failures propagate.
- Never mock or inject the staging UI or replace real outcome assertions with constants.
- For existing suites, do not edit package.json, lockfiles, tsconfig or Playwright configuration.
Report conflicting repository patterns as conflicts, never recommend or copy them.
"""
