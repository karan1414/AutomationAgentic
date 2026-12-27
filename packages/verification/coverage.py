"""Evidence for the supported literal Playwright UI assertions in hosted batches."""

import re
from dataclasses import dataclass

from tree_sitter import Parser

from packages.core import Failure
from packages.core.safety import safe_path

from .page_objects import LocatorTrace
from .playwright import arguments, children, literal, member, spelling
from .source import LANGUAGE, reject_source

REPORTER = """module.exports = class {
  constructor() { this.events = []; }
  onStepEnd(test, result, step) {
    if (step.category === 'expect' && /^coverage:[a-f0-9]{24}$/.test(step.title) && step.location) {
      this.events.push([test.title, step.title, step.location.file, step.location.line]);
    }
  }
  onEnd() {
    require('node:fs').writeFileSync('/tmp/assertions.json', JSON.stringify(this.events));
  }
};
"""


def target(outcome):
    outcome = re.sub(r"^[^:]+\.(?:feature|txt): ", "", outcome, flags=re.I)
    text = re.sub(r"^Case \d+:\s*", "", outcome).strip().rstrip(".")
    text = re.sub(
        r"^(?:I (?:should |can )?see |I should have |Expect |the )+", "", text, flags=re.I
    )
    heading_text = re.fullmatch(r"heading text (?:is|equals) (.+)", text, flags=re.I)
    if heading_text:
        return heading_text[1].strip("'\""), "heading", "toHaveText"
    text = re.sub(
        r"\s+(?:is |should be |to be )?(?:visible|displayed|appears)$", "", text, flags=re.I
    )
    heading = text.lower().endswith(" heading")
    if heading:
        text = text[: -len(" heading")]
    return text.strip().strip("'\""), "heading" if heading else "", "toBeVisible"


@dataclass(frozen=True)
class AssertionRegion:
    name: str
    start: int
    end: int


class CoverageFailure(Failure):
    def __init__(self, summary, region=None):
        super().__init__("verification_failed", summary)
        self.region = region


def require_local_repair(previous, candidate, region):
    old = previous.files[region.name].encode()
    new = candidate.files.get(region.name, "").encode()
    prefix, suffix = old[: region.start], old[region.end :]
    if (
        previous.files.keys() != candidate.files.keys()
        or previous.tests != candidate.tests
        or previous.mapping != candidate.mapping
        or previous.reused != candidate.reused
        or any(
            candidate.files[name] != text
            for name, text in previous.files.items()
            if name != region.name
        )
        or not new.startswith(prefix)
        or not new.endswith(suffix)
        or len(new) <= len(prefix) + len(suffix)
    ):
        raise CoverageFailure("The coverage repair changed code outside the rejected assertion.")
    replacement = new[len(prefix) : len(new) - len(suffix)]
    parsed = Parser(LANGUAGE).parse(b"async function check() { " + replacement + b"; }")
    declarations = children(parsed.root_node)
    if not parsed.root_node.has_error and len(declarations) == 1:
        statements = children(declarations[0].child_by_field_name("body"))
        if len(statements) == 1 and statements[0].type == "expression_statement":
            expr = children(statements[0])
            if len(expr) == 1 and expr[0].type == "await_expression":
                calls = children(expr[0])
                if len(calls) == 1 and calls[0].type == "call_expression":
                    return
    raise CoverageFailure("The coverage repair must replace only one awaited assertion.")


def assertion_locations(patch, evidence, snapshot=None, secrets=()):
    if not evidence.coverage:
        return {}
    found = {}
    rejected = {}
    seen = set()
    requested = {marker: outcome for outcome, marker in evidence.coverage.items()}
    trace = LocatorTrace(snapshot, patch.files)
    for name in patch.tests:
        safe_path(name)
        text = patch.files[name]
        source = text.encode()
        tree = Parser(LANGUAGE).parse(source).root_node
        pending = [tree]
        while pending:
            node = pending.pop()
            pending.extend(node.named_children)
            if node.type != "call_expression" or node.child_by_field_name("optional_chain"):
                continue
            expect_call, method = member(node.child_by_field_name("function"))
            if (
                not expect_call
                or expect_call.type != "call_expression"
                or expect_call.child_by_field_name("optional_chain")
                or spelling(expect_call.child_by_field_name("function")) != "expect"
            ):
                continue
            args = arguments(expect_call)
            marker = literal(args[1]) if len(args) == 2 else None
            if marker not in requested:
                continue
            outcome = requested[marker]
            if marker in seen:
                raise CoverageFailure(f"More than one assertion claims this outcome: {outcome}")
            seen.add(marker)
            reason = mismatch(trace, args[0], node, method, tree, name, outcome)
            if reason:
                assertion = node.parent if node.parent.type == "await_expression" else node
                region = AssertionRegion(name, assertion.start_byte, assertion.end_byte)
                rejected[marker] = (region, text, reason)
                continue
            found[marker] = (
                patch.mapping[outcome],
                "/tmp/repo/" + name,
                node.start_point.row + 1,
                node.end_point.row + 1,
                outcome,
            )
    missing = [marker for marker in requested if marker not in found]
    if missing:
        marker = missing[0]
        outcome = requested[marker]
        reason = f"An outcome has no matching literal assertion. Expected: {outcome}."
        if marker in rejected:
            region, text, issue = rejected[marker]
            try:
                reject_source(
                    region.name,
                    text,
                    len(text.encode()[: region.start].decode()),
                    f"{reason} {issue}",
                    "Replace only this check with one awaited expect using the same outcome ID and an exact locator.",
                    secrets,
                    code="verification_failed",
                )
            except Failure as exc:
                raise CoverageFailure(exc.summary, region if len(missing) == 1 else None) from None
        raise CoverageFailure(f"{reason} No assertion with its outcome ID was found.")
    return found


def mismatch(trace, subject, node, method, tree, name, outcome):
    expected, role, matcher = target(outcome)
    if node.parent.type != "await_expression":
        return "The assertion is not awaited."
    if method != matcher:
        return f"Found {method}; this outcome requires {matcher}."
    resolved = trace.resolve(subject, node, tree, name)
    if not resolved:
        if subject.type in {"identifier", "member_expression"}:
            return "Could not trace this locator to an exact Playwright locator."
        return (
            "The locator is not a supported literal locator; visibility checks require exact: true."
        )
    actual_role, exact_name = resolved
    if not expected or (role and actual_role != role):
        return f"The assertion must use the {role or 'expected'} locator."
    values = arguments(node)
    if matcher == "toBeVisible" and not values and exact_name == expected:
        return None
    if (
        matcher == "toHaveText"
        and len(values) == 1
        and literal(values[0]) == expected
        and (exact_name is None or exact_name == expected)
    ):
        return None
    return "The locator name or asserted value does not match the requested outcome."


def require_executed(expected, events):
    observed = {(title, marker, name, line) for title, marker, name, line in events}
    for marker, (title, name, first, last, outcome) in expected.items():
        if not any((title, marker, name, line) in observed for line in range(first, last + 1)):
            raise CoverageFailure(
                f"A matching assertion did not execute in its mapped Playwright test. "
                f"Expected: {outcome}. File: {name.removeprefix('/tmp/repo/')}:{first}."
            )
