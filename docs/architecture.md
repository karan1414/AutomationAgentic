# AutomationAgentic technical architecture

AutomationAgentic is a Next.js web app, a FastAPI backend, and a background worker. The worker uses AI to propose test code, then verifies it with Playwright. In the email sign-in workspace, verification and GitHub publication are separate jobs: verification produces a saved batch; only an explicit user action can publish it.

For the user-facing workflow, see [How AutomationAgentic works](how-it-works.md).

## System diagram

```mermaid
flowchart LR
    User["User in browser"] --> Web["Next.js UI"]
    Web -->|"Same-origin API requests"| API["FastAPI"]
    API -->|"Email link and sign-in exchange"| Auth["Supabase Auth"]
    API -->|"Check repository access and read review base"| GitHub["GitHub"]
    API -->|"Projects, approvals, jobs and review data"| DB[("PostgreSQL")]
    API -->|"Store or rotate credentials"| Vault[("Encrypted file vault")]

    DB -->|"Read queued job IDs"| Dispatcher["Dispatcher"]
    Dispatcher -->|"Job IDs only"| Redis[("Redis")]
    Redis --> Worker["Celery worker"]
    Worker -->|"Claim jobs and save results"| DB
    Worker -->|"Read project or test credentials"| Vault
    Worker -->|"Read pinned source; publish only in publish job"| GitHub

    subgraph Execution["Disposable execution environments"]
        Agent["Hermes agent"]
        Inspector["Playwright browser inspection via MCP"]
        Runner["Playwright verification runner"]
        Agent --> Inspector
    end

    Worker -->|"Analyze, inspect and generate"| Agent
    Worker -->|"Verify candidate code"| Runner
    Agent -->|"Filtered context and structured requests"| AI["OpenAI or Azure OpenAI"]
    Inspector -->|"Inspect locators and actions"| Stage["Approved staging site"]
    Runner -->|"Run and report tests"| Stage
```

| Component | Responsibility |
| --- | --- |
| [Web UI](../apps/web/src/app) | Sign-in, repository and AI setup, rule review, batch uploads, progress, read-only diff, and draft PR action. |
| [API](../apps/api/main.py) | Checking the session and project owner, validating input and connections, queuing work, and serving results. It doesn’t run generated tests. |
| [PostgreSQL store](../packages/store/__init__.py) and [schema](../database/schema.sql) | Durable project ownership, immutable approvals, batch inputs and results, verified changes, and publication requests. |
| [Dispatcher and worker](../apps/worker/main.py) | Redis delivers job IDs. The worker claims a job in PostgreSQL with an expiring lease and records progress and results there. Expired work can be reclaimed without relying on browser or Redis history. |
| [Hermes adapter](../packages/runtime/intelligence.py) and [verification runner](../packages/verification/__init__.py) | Hermes proposes rules or code from bounded inputs. A separate runner applies policy and runs tests; the model does not decide the verdict. |
| [GitHub adapter](../packages/github/__init__.py) and [encrypted vault](../packages/runtime/vault.py) | The adapter fetches immutable source and creates draft PRs when authorized. The vault stores credential values separately; PostgreSQL holds references. |

## What happens during a run

### Connect and approve

1. The API completes the email sign-in exchange with Supabase, then establishes an app session. The verified provider identity determines the project owner. GitHub authorization is separate: the user supplies a fine-grained token for the selected repository and branch.
2. The project stores an AI connection for OpenAI or Azure OpenAI. The API checks access before accepting new hosted analysis work. A read check does not prove that GitHub will accept a later write.
3. The worker analyzes a specific repository commit. It collects bounded source excerpts and proposes framework rules and findings. The user reviews and approves a version. New analysis creates a new proposal without rewriting old approvals.

### Verify a batch

1. The API saves the uploaded inputs, pins the approved rules, and puts the staging URL and optional test account details in the vault. The worker pins the base commit on checkout and uses that commit for the run and its retries.
2. For each file, the worker identifies the requested outcomes, retrieves relevant repository code, inspects the staging UI with Playwright MCP, and asks Hermes for a candidate patch. Existing helpers can be reused; the worker, not the model, controls the order of operations.
3. The runner checks the patch, runs applicable type and lint checks, and executes Playwright in a separate container. The [coverage verifier](../packages/verification/coverage.py) reads the TypeScript syntax to match outcome IDs to supported assertions. It accepts formatting differences and traceable page-object locators, then checks Playwright’s report to confirm the right assertion ran in the mapped test. Repairs are limited; the targeted coverage repair may only change the rejected assertion.
4. The [batch workflow](../apps/worker/batches.py) combines the per-file patches and verifies them again. If any file is unverified, edits conflict, or the combined checks can’t be verified, the batch is blocked. A reproducible assertion failure is recorded separately from a pass. An eligible batch gets an immutable review artifact containing the saved patch and results, bound to a digest, the base commit, and the rule version.

### Review and publish

```mermaid
sequenceDiagram
    actor User
    participant UI as Web UI
    participant API as FastAPI
    participant DB as PostgreSQL
    participant Worker as Background worker
    participant GitHub

    User->>UI: Verify batch
    UI->>API: Submit files and staging settings
    API->>DB: Save batch and pin approved rules
    DB-->>Worker: Dispatcher delivers job ID via Redis
    Worker->>GitHub: Read source at pinned commit
    Worker->>Worker: Generate and verify each file, then combined patch
    alt Any file or combined patch is unverified
        Worker->>DB: Record blocked batch
        UI->>API: Read results
        API-->>UI: Show reasons, with no publish action
    else Batch eligible for review
        Worker->>DB: Save exact patch, results, and digest
        User->>UI: Review changes
        UI->>API: Request saved review
        API->>GitHub: Read original files at pinned commit
        API-->>UI: Show read-only diff
        User->>UI: Create draft PR
        UI->>API: Submit reviewed digest and request ID
        API->>DB: Queue separate publication job
        DB-->>Worker: Dispatcher delivers publication job ID
        Worker->>GitHub: Recheck repository, access, and base branch
        alt Base moved or access rejected
            Worker->>DB: Record failure without creating a PR
        else Publication authorized
            Worker->>GitHub: Use stable batch branch and create or recover draft
            Worker->>DB: Save draft link
            UI->>API: Read publication result
            API-->>UI: Show draft link
        end
    end
```

The [publication workflow](../apps/worker/flow.py) rechecks the saved digest and current base before publishing. The draft uses the saved patch; it is not regenerated during review or publication. Request IDs are recorded against publication attempts, so a replay returns that attempt. An explicit retry can start a new attempt after failure, but uses the same batch branch and checks for an existing draft. If a published draft’s base has moved, the review warns that it needs re-verification. The app never merges a PR.

## Trust boundaries and deployment

- **Identity and secrets.** API requests are scoped to the signed-in owner. The GitHub token is used by the repository adapter, the AI key by the model adapter, and staging credentials by the browser and runner when needed. Redis carries job IDs rather than credentials or test data. Generated code can use the staging test account; use a dedicated test account, not a personal or production account.
- **Isolation.** Repository content and generated code are untrusted. The agent and runner use disposable Docker environments with restricted network access. The trusted worker and dispatcher have Docker host access; the public-facing processes and sandboxed test code do not. This is not a hardened public multi-tenant service.
- **Supported scope.** The pilot targets GitHub.com, Playwright Test, TypeScript, Chromium, and an allowlisted HTTPS staging site. Existing suites need root npm metadata and a lockfile; repositories without package metadata can use the starter setup. Prefer human review and CI for changes the app cannot prove.
- **Run modes.** [Compose](../compose.yaml) runs the application services. The [local login demo](../compose.login-demo.yaml) adds local Supabase Auth and a Mailpit inbox, so links are captured locally rather than sent to real inboxes. The older no-login demo and GitHub App flows are separate; their single-test publication behavior is not the hosted review-first workflow.

See [pilot setup](hosted-pilot-setup.md) for sign-in, repository and staging configuration, [operations](operations.md) for backups and monitoring, and [OpenAPI](../contracts/openapi.yaml) for the API contract.
