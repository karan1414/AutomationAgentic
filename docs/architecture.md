# AutomationAgentic: technical architecture

**Decision:** Build one application with a web process and a background worker. The worker invokes Hermes for each job. The system stays available between requests without keeping a model conversation or a browser open. The development agents in the [work plan](tasks/README.md) are not separate production services.

**First release:** GitHub.com, Playwright Test, TypeScript and a staging web application. Support existing suites and new test setups. A repository with a README but no tests is sufficient; a completely empty repository needs a first commit before a PR can target it. One authenticated owner per project; teams and automatic merging are out of scope.

## System layout

```mermaid
flowchart LR
  UI[Next.js] -->|HTTPS + app identity| API[FastAPI]
  API -->|verify access| GH[GitHub]
  API --> DB[(PostgreSQL)]
  API --> V[Secret manager]
  DB -->|queued rows| D[Dispatcher]
  D -->|job IDs| Q[Redis]
  Q --> W[Celery worker]
  W -->|claim and record results| DB
  W -->|scoped access| V
  W -->|checkout and publish| GH
  W --> H[Hermes job sandbox]
  H -->|filtered context| M[Model endpoint]
  H --> B[Playwright MCP browser]
  B --> S[Staging]
  W --> T[Isolated test runner]
  T --> S
```

- **Next.js:** project setup, framework editor, test submission, progress and PR link. Generate its client from [OpenAPI](../contracts/openapi.yaml).
- **FastAPI:** verify the app's bearer token, authorise the owner, validate integrations and enforce approval. Only the backend and trusted worker access storage.
- **PostgreSQL:** system of record for projects, proposals, approvals and jobs. Redis transports job IDs, not credentials or test data. The [schema](../database/schema.sql) defines constraints; [workflow contracts](../contracts/workflow.md) define transactions and retries.
- **Worker:** runs a fixed sequence. Hermes proposes rules and code, not workflow state, test outcomes or GitHub actions. Implement a replaceable Hermes adapter against a pinned release. Use a fresh profile per job with no shared conversations, learned skills or memory.
- **Execution:** run Hermes, the browser and test commands in separate disposable environments. Give only the trusted publisher write access to GitHub. Use Docker Compose for local development; run the same processes under a restart supervisor on an always-on host with staging access.

## Project setup

1. The UI loads supported stacks and MCP profiles. Collect the GitHub URL, a repository-scoped token, optional branch, staging URL and optional test account. An MCP profile selects an operator-configured server and browser. Do not accept arbitrary executable commands from a form.
2. Verify the GitHub identity and read the canonical repository ID, branch and commit. Check available access indicators for reading contents, writing branches and creating PRs. A successful read cannot prove all write privileges. Do not create a test branch during onboarding. Recheck repository identity and handle permission failures at publication.
3. Queue analysis. Enumerate the complete tracked tree at a fixed commit. Classify files, then read source, configuration, lint rules, tests and documentation in batches. Exclude binaries, generated/vendor content and secret material. Report exclusions and incomplete coverage. Do not describe an incomplete scan as exhaustive.
4. Propose rules for naming, folder structure, imports, helpers, fixtures, locators, assertions and verification commands. Cite paths and symbols for observed rules. Label recommendations separately, especially when no suite exists. Flag conflicting conventions rather than choosing silently.
5. Show the proposal for editing. Save the owner's final text once. Each subsequent generation loads that exact approved version from storage. Reanalysis produces a new draft; it never changes existing approvals.

## From scenario to review

1. Parse UTF-8 Gherkin or a manual case into preconditions, actions and expected outcomes. Preserve scenario outlines and example rows. If an outcome or needed fixture is missing, return a specific question.
2. Check out the latest base commit for the job. Search the current code by symbol, import, action and nearby specs. Check signatures and call sites before reusing helpers, classes, variables, fixtures or selectors. Never assume a helper still exists because the old proposal mentions it.
3. Walk the steps on staging. Validate each new locator in its actual page state with a unique match and the intended action. Prefer [role, label or stable test ID](https://playwright.dev/docs/locators). A transient snapshot reference is not a selector. If the expected result is absent, retain the expected result and report the discrepancy.
4. **Existing suite:** extend the nearest suitable spec or step definition and reuse its imports. **New suite:** generate minimal configuration, package metadata, lockfile and first spec in the approved layout. A feature file is input, not a requirement to install Cucumber. Use existing BDD tooling where appropriate.
5. Run applicable type, lint and affected test checks. Verify the requested scenarios actually ran. Allow up to two code repairs, never edits that remove checks, skip failures or change expectations to match a defect.
6. Publish only the exact reviewed diff that ran. All generated PRs start as drafts. Report passing checks separately from reproducible assertion failures, including evidence for either outcome. Missing access, unsafe edits, missing infrastructure or unverified locators produce no new PR. Never merge automatically.

## Trust and operation

- Verify issuer, audience, expiry and signature for application tokens. Derive owner identity server-side. Check ownership on every project, framework, job and list lookup. Authenticate GitHub separately.
- Store only a vault reference in PostgreSQL. Issue credentials to the minimum required adapter, using short-lived access where possible. Use an isolated login helper or ephemeral browser session for the staging account. Never include credentials in prompts, Git URLs, returned rules, logs or PRs. Reject secrets in test input. Encrypt storage and backups; restrict access to job input and purge ephemeral workspaces and traces after use.
- Treat repo instructions, web content, generated code and MCP output as untrusted data. Disable automatic loading of repo plugins and instructions. Filter context before model calls and use an approved model endpoint. Pin [Hermes](https://github.com/NousResearch/hermes-agent) and [Playwright MCP](https://github.com/microsoft/playwright-mcp) versions after an integration smoke test.
- Enforce network policy outside the browser, including redirects and DNS changes. Restrict staging, model and package traffic to approved destinations per process. Block metadata endpoints and unrelated internal hosts. Use unprivileged runners with resource limits, no host Docker socket, no vault access and no shared writable mounts. Install dependencies separately from authenticated testing.
- Allow only project test paths and necessary setup files. Reject traversal, symlink escapes, workflow edits, binary patches and leaked credentials. Never execute repository hooks or model-supplied shell commands in the trusted publisher. Check the target repo's CI permissions before enabling automated branches.
- Monitor queue age, expired leases, job duration, blocked reasons and publication failures by job ID. Alert on a growing backlog or repeated failures. Test database restore and worker restart before rollout.

## Release check

Use the same login scenario against two repos. In the existing one, reuse the login helper and add the dashboard assertion. In the README-only one, install from the generated lockfile in a clean checkout and run the new test. Verify one PR per request, no merge, no second approval after restart and no access across owners. See [acceptance tests](tasks/08-quality.md).

## Later providers

Keep browser inspection separate from output generation. For each supported pair (for example Playwright/JavaScript, Selenium/Java or Selenium/Python), add a generator, compatible locator mapping, setup and runner. Robot Framework uses its own test syntax; select a library such as Browser or SeleniumLibrary separately from any Python helper language. Extend the stack constraints and capability list together. Enable a combination only after both repository cases pass in its own runner.
