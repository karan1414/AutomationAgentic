# Agent 1 — Next.js project and review screens

**Own:** apps/web/. Use the [HTTP sequence](../../contracts/workflow.md#http-sequence) and [OpenAPI](../../contracts/openapi.yaml). Start with mocked responses.

1. Generate typed API bindings. Wire application login and list projects. Build the onboarding form from capabilities, including optional account and MCP settings. Mask secrets, clear them after submission and never persist them in browser storage or telemetry.
2. After creation, submit analysis and show progress. Allow reopening a project and retrying analysis independently. Show evidence, editable proposal and the approved version separately. Send the full edited text. Reload on stale approval instead of overwriting it.
3. Support pasted cases and UTF-8 feature files. Show the pinned rule version, job stage, repair count, safe result, blocked remedy and PR link. Restore history after refresh and stop polling terminal jobs. Offer credential replacement.

**Done when:** UI tests cover invalid token, double submission with a shared key, stale approval, a newer draft beside an active version, blocked input and both PR outcomes. Confirm no GitHub token appears in saved client state.
