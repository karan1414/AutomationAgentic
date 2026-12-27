"""Snapshot-local, bounded source inventory. No shell, imports or following symlinks."""

import os
import re
from collections import Counter
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, Field

from packages.core import AnalysisResult, RepositoryFindings, Scenario, Snapshot
from packages.core.test_policy import RESTRICTIONS

from . import Hermes

EXCLUDED = {
    ".git",
    "vendor",
    "build",
    "dist",
    ".next",
    "node_modules",
    "coverage",
    "playwright-report",
    "test-results",
    "__pycache__",
    ".yarn",
    ".venv",
}
PRIVATE = re.compile(
    r"(?i)(?:^\.env|credential|secret|auth\.json|storage[-_]?state|\.pem$|\.key$|"
    r"\.min\.|lock\.json|\.lock$|\.npmrc|\.p12$|\.map$)"
)
SOURCE = {
    ".md",
    ".txt",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".json",
    ".mjs",
    ".cjs",
    ".mts",
    ".cts",
    ".yaml",
    ".yml",
    ".feature",
    ".py",
    ".java",
    ".robot",
    ".toml",
    ".ini",
}
CONTROL = {
    "package.json",
    "tsconfig.json",
    "playwright.config.ts",
    "playwright.config.js",
    "readme.md",
    "contributing.md",
    ".editorconfig",
    ".prettierrc",
    ".eslintrc",
}
BATCH = 36_000


class Rules(BaseModel):
    text: str = Field(min_length=1, max_length=12_000)
    framework: str = Field(min_length=1, max_length=400)
    test_folders: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(max_length=20)
    reusable_helpers: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(max_length=30)
    conflicts: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(max_length=20)


def terms(text: str) -> set[str]:
    pieces = re.sub(r"([a-z])([A-Z])", r"\1 \2", text).lower()
    return set(re.findall(r"[a-z0-9]{3,}", pieces)) - {
        "the",
        "for",
        "and",
        "then",
        "given",
        "when",
        "with",
        "that",
        "this",
        "from",
        "should",
    }


def inventory(root: Path, model: Hermes, query: str = "") -> tuple[list[str], str]:
    stats = Counter()
    ranked = []
    phrases = terms(query)
    for directory, folders, files in os.walk(root):
        # Count skipped trees rather than traversing dependency caches.
        keep = [
            name
            for name in folders
            if name not in EXCLUDED and not (Path(directory) / name).is_symlink()
        ]
        stats["ignored trees"] += len(folders) - len(keep)
        folders[:] = sorted(keep)
        for name in sorted(files):
            path = Path(directory) / name
            key = path.relative_to(root).as_posix()
            if path.is_symlink() or not path.is_file() or PRIVATE.search(name):
                stats["sensitive/generated or link"] += 1
                continue
            if path.suffix.lower() not in SOURCE and name.lower() not in CONTROL:
                stats["non-source"] += 1
                continue
            try:
                with path.open("rb") as data:
                    raw = data.read(96_001)
                if b"\x00" in raw:
                    stats["binary"] += 1
                    continue
                text = raw[:96_000].decode("utf8", "replace")
            except OSError:
                stats["unreadable"] += 1
                continue
            if len(raw) > 96_000:
                stats["prefix only"] += 1
            score = (
                10 * len(phrases & terms(key))
                + len(phrases & terms(text))
                + (8 if name.lower() in CONTROL else 0)
                + (6 if re.search(r"(?i)test|spec|page|fixture|helper|utils|login", key) else 0)
            )
            stats["source files"] += 1
            # Retain only the most relevant excerpts, but inspect the whole tree for candidates.
            if len(ranked) >= 256 and score <= ranked[-1][0]:
                continue
            if len(text) > 12_000:
                stats["excerpted"] += 1
                snippets = [text[:3200]]
                for line in text.splitlines():
                    if terms(line) & phrases or re.search(
                        r"\b(import|export|class|async|test)\b", line
                    ):
                        snippets.append(line[:400])
                text = "\n".join(snippets)[:12_000]
            ranked.append((score, model.clean(f"{key}\n{text}")))
            ranked.sort(key=lambda item: -item[0])
            del ranked[256:]
    budget = BATCH if query else BATCH * 6
    batches = []
    current = ""
    selected = 0
    for _, item in ranked:
        if len(current) + len(item) + 2 > BATCH:
            batches.append(current)
            current = ""
            if len(batches) * BATCH >= budget:
                break
        current += item + "\n\n"
        selected += 1
    if current:
        batches.append(current)
    stats["outside context budget"] = stats["source files"] - selected
    return batches, "; ".join(f"{k}: {v}" for k, v in sorted(stats.items()))


def analyse(snapshot: Snapshot, model: Hermes) -> AnalysisResult:
    batches, coverage = inventory(snapshot.root, model)
    prompt = (
        "Report observed facts separately from the editable rules in text. Describe the observed "
        "framework and language, or say no framework was found in the scanned files. List observed "
        "test folders. For each reusable helper, cite its repository-relative path and symbol. "
        "List conflicting conventions or unsupported patterns with the path where each was found. "
        "Use empty lists when nothing was found; do not put recommendations in the findings. "
        "In the rules, prioritise configuration and recommend how to write tests. If no existing "
        "suite is evident, recommend a NEW Playwright Test TypeScript setup in the rules only. "
        "Do not invent files, commands or observations. " + RESTRICTIONS
    )
    parts = [model.ask(prompt, {"source": batch}, Rules) for batch in batches or [""]]
    result = (
        parts[0]
        if len(parts) == 1
        else model.ask(
            prompt + " Consolidate these partial reports and remove duplicate findings.",
            {"reports": [part.model_dump() for part in parts]},
            Rules,
        )
    )
    return AnalysisResult(
        model.clean(f"{result.text}\n\n{RESTRICTIONS}"),
        RepositoryFindings(
            framework=model.clean(result.framework),
            test_folders=[model.clean(item) for item in result.test_folders],
            reusable_helpers=[model.clean(item) for item in result.reusable_helpers],
            conflicts=[model.clean(item) for item in result.conflicts],
            scan_coverage=coverage,
        ),
    )


def retrieve(snapshot: Snapshot, rules: str, scenario: Scenario, model: Hermes) -> str:
    # A fresh inventory avoids stale symbol references after a refactor.
    batches, stats = inventory(snapshot.root, model, scenario.input_text + "\n" + rules[:2500])
    return f"SHA: {snapshot.sha}\n{stats}\n" + "".join(batches)
