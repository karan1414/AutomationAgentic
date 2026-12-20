# Agent 3 — GitHub adapter

**Own:** packages/github/. Implement verifyRepo, checkout and publish from the [workflow](../../contracts/workflow.md). Use a fake GitHub server and disposable local repositories first.

1. Validate GitHub.com URL and branch syntax. Resolve canonical numeric repository ID, default branch, base commit and available permission indicators. Distinguish missing base, permission denial, rate limits and outages. Never assume read access proves write access.
2. Fetch the chosen SHA using a credential helper without persisting a token. Disable hooks, submodule execution and automatic credential forwarding. Pass only a clean credential-free snapshot to other modules.
3. Implement deterministic branch naming, validated patch application, commit recording and [publication recovery](../../contracts/workflow.md#publication-and-recovery). Include requested behaviour, reused symbols, rule version and actual check evidence in the PR. Never merge or force-push.

**Done when:** tests cover invalid token, renamed or replaced repo, missing branch, unsafe path, mismatched digest, divergent remote ref, lost push/PR responses and an already closed PR. Demonstrate a single PR under repeated delivery.
