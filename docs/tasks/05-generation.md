# Agent 5 — Playwright inspection and test generation

**Own:** packages/generation/. Consume the Hermes adapter, approved rules, repository candidates and scoped browser session. Return the [inspection and generation results](../../contracts/workflow.md#worker-interfaces); do not push code.

1. Parse Gherkin scenarios, outlines and examples or manual actions and outcomes. Preserve expected behaviour. Return needs_input for missing prerequisites or assertions.
2. Connect the selected MCP profile to an isolated staging session. Record the page state, locator strategy and unique match for each new target. Recheck existing selectors in context. Block if a required action cannot be grounded. Keep credentials and transient browser IDs out of generated code.
3. Reuse existing symbols before adding code. Return a focused patch and scenario-to-test mapping. For a new suite supply reproducible minimal setup. For repairs consume only the prior patch and redacted diagnostics alongside the original request and rules.

**Done when:** both input formats produce runnable TypeScript against both fixtures. The existing project uses its login helper without duplication. Ambiguous targets stop generation, a wrong app result does not rewrite the expected result, and the generated diff contains no session data.
