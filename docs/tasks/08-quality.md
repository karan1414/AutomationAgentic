# Agent 8 — Acceptance and security tests

**Own:** tests/acceptance/ and tests/fixtures/. Start before integration. Supply a deterministic staging login site, a repo with LoginPage.signIn and an existing test, and a README-only repo. Provide a fake identity issuer, GitHub responses and browser fixtures. Use synthetic accounts only.

## Acceptance matrix

| Case | Required observation |
|---|---|
| Both repos × manual case and feature input | Four clean runs. Correct location, original expectations, one PR per job. Existing helper reused; new suite runs from its lockfile. |
| Approval and drift | Reject generation before approval. Save edited rules, restart, then use them without another prompt. A later draft does not replace them. |
| Stale checkout | Rename the helper between analysis and generation. Use the current symbol or report a specific incompatibility. |
| Ambiguity and defects | Missing account or ambiguous button blocks with a remedy. A reproducible wrong heading preserves the assertion and yields a draft, never a pass. |
| Failed execution | No tests, skipped cases, timeouts and missing infrastructure cannot yield a successful PR. No third repair. |
| Recovery | Duplicate delivery, broker loss and crashes after push and after PR creation converge on one branch and one PR. |
| Isolation | Wrong owner cannot list or fetch another project. Malicious repository instructions, arbitrary MCP commands, redirect escapes, path traversal and secret-bearing patches cannot cross trust boundaries. |
| Credential handling | Rotate credentials, reject invalid access and search model inputs, logs, diffs and PRs for synthetic secret markers. |

**Done when:** publish a reproducible test command and a report mapping each row to evidence. Label mocks, real staging runs and skipped checks separately. Use only designated test repositories for external writes. Report failing cases to the relevant owner and repeat after fixes.
