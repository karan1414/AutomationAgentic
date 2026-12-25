"""Parse TypeScript as data, preserving original character offsets for diagnostics."""

from collections import Counter

import tree_sitter_typescript
from tree_sitter import Language, Parser

from packages.core import Failure
from packages.core.safety import SECRET
from packages.core.test_policy import DISABLED_CHECKS, SUPPRESSIONS

LANGUAGE = Language(tree_sitter_typescript.language_typescript())


def disabled_checks(text):
    raw = text.encode("utf8")
    tree = Parser(LANGUAGE).parse(raw)
    offsets = []
    for index, char in enumerate(text):
        offsets.extend([index] * len(char.encode("utf8")))
    offsets.append(len(text))
    code = list(text)
    comments = []
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type in {"comment", "string", "string_fragment", "regex"}:
            start, end = offsets[node.start_byte], offsets[node.end_byte]
            if node.type == "comment":
                comments.extend(
                    (match.group(), start + match.start())
                    for match in SUPPRESSIONS.finditer(text[start:end])
                )
            for i in range(start, end):
                if code[i] not in "\r\n":
                    code[i] = " "
        else:
            stack.extend(reversed(node.children))
    found = [(match.group(), match.start()) for match in DISABLED_CHECKS.finditer("".join(code))]
    return sorted(found + comments, key=lambda item: item[1])


def added_check(previous, candidate):
    remaining = Counter(value for value, _ in disabled_checks(previous))
    for value, offset in disabled_checks(candidate):
        if remaining[value]:
            remaining[value] -= 1
        else:
            return value, offset
    return None


def reject_source(
    name, text, offset, reason, correction, secrets=(), *, original=False, code="unsafe_change"
):
    number = text.count("\n", 0, offset) + 1
    lines = text.splitlines()
    line = lines[number - 1] if lines else ""
    for secret in secrets:
        if secret:
            line = line.replace(secret, "[REDACTED]")
            name = name.replace(secret, "[REDACTED]")
    # Withhold the whole source line for recognized token/key/credential literals.
    if SECRET.search(line):
        line = "[REDACTED: sensitive source line]"
    if SECRET.search(name):
        name = "[REDACTED path]"
    line = "".join(ch if ch.isprintable() else " " for ch in line).strip()
    message = (
        f"{reason}\nFile: {name}\n{'Original line' if original else 'Line'}: {number}"
        f"\nCode: {line[:300]}\nCorrection: {correction}"
    )
    raise Failure(code, message)
