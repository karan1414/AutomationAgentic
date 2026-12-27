# AutomationAgentic

Turn a Gherkin feature or a plain-English test case into a Playwright TypeScript pull request. Hermes analyses the current repository and proposes code, Playwright MCP checks the staging UI, and an isolated runner verifies the change. The backend controls approval and publication. Nothing merges automatically.

## Hosted pilot

For passwordless email sign-in and project-specific AI credentials, see the [hosted pilot setup](docs/hosted-pilot-setup.md).

## Run locally

Requires Docker with Compose v2, Make and Python 3 on a trusted development machine. Start Docker first. No local Hermes installation is needed. The first build downloads the pinned Hermes revision, Playwright, Node and Python dependencies.

1. Run `make init` in this directory. It creates a private `.env` once. Keep the credentials and vault key it generates; replacing them can break access to existing data.
2. Edit `.env` for live use. Set `STAGING_HOSTS` to comma-separated exact hostnames (not URLs), `HERMES_MODEL` to your provider's model ID, and `HERMES_API_KEY` to that provider's key. Change `HERMES_BASE_URL` if needed. Use an HTTPS Chat Completions-compatible endpoint and a model that returns structured JSON. Without these values you can sign in, but cannot complete live onboarding and generation.
3. For a shared local demo without sign-in, set `LOCAL_DEMO=1` and keep `PUBLIC_ORIGIN=http://127.0.0.1:3030`. Prepare a snapshot with `python3 infra/demo.py /path/to/trusted/checkout NUMERIC_GITHUB_REPO_ID`. Only committed files from the current branch are included. Use a trusted repository without tracked secrets. Do not publish the demo port or use a tunnel: anyone with access shares this workspace and can launch model and browser jobs.
4. Run `make up` and open [Projects](http://127.0.0.1:3030). Select **New project**, enter a project name, approved staging URL and optional test account, then **Connect and analyse**. For live repository access without app login, open **GitHub repository access** on the project, paste a repository-scoped token with Contents and Pull requests read/write, and click **Save GitHub access**. Tokens are encrypted, survive restarts, and are never returned to the browser. Saving access preserves your staging credentials; replacing staging credentials preserves repository access. Without a saved token the local snapshot flow remains available. Hosted deployments can instead [configure GitHub sign-in and repository access](docs/github-setup.md).
5. After connecting a token, click **Analyse repository** to review the latest base-branch code. Review the proposed rules and any scan exclusions. Edit and approve once. Submit a test case with an explicit outcome or upload a UTF-8 feature. Review the job status and PR link. A new analysis creates a draft and leaves existing approval active until replaced.

Example input: **Sign in using the staging account. Verify that the Dashboard heading appears.** Do not put credentials in test requests or rules.


### Generated-test restrictions

Framework analysis and generation share the same execution policy: missing credentials must
raise a clear error, never skip a test. Focused/expected-failure modifiers, check-suppression
directives, and error-catching handlers are rejected. Existing assertions must remain intact.
Conflicting repository conventions should be flagged rather than adopted. Validation errors
identify the source file and line, show a redacted snippet and explain the correction.
Comments and string literals mentioning a prohibited test modifier are not executable code.
Approved framework versions remain immutable; approve a corrected new version for future runs.

## What runs

- Next.js on loopback port 3030 proxies the API to FastAPI. Override `WEB_PORT` if needed. PostgreSQL stores project rules and job state. A dispatcher sends queued IDs through Redis to Celery. Restarts recover queued work and expired leases. Compose keeps processes running while Docker and the host are awake.
- Each job pins its approved rules and base commit. A new Docker sandbox per intelligence stage invokes the Hermes adapter with tools disabled. A typed controller executes browser actions via Playwright MCP; the LLM does not get an unrestricted shell. The runner uses another container. Only the trusted GitHub adapter can create a branch or PR.
- The default managed Chromium MCP needs no token. Optional `MCP_SERVERS=qa=https://mcp.example.org/mcp` registers a named Playwright Streamable HTTP endpoint. Choose it in the project form and supply its optional bearer token there. Only register trusted endpoints with their own site restrictions and isolated sessions: a remote browser receives page interactions and staging credentials.
- Use `docker compose up -d --wait` after editing environment values. Use `make up` after source changes. Check `docker compose ps` and `docker compose logs --tail 50 worker dispatcher`. Run `make down` to stop while retaining database and vault volumes. For continuous operation deploy on an always-on, dedicated Docker host.

## MVP limits

- GitHub.com, root npm Playwright Test suites, TypeScript, Chromium, and new suites in repositories without package metadata. Existing projects need a working root package-lock.json. Monorepos, custom build steps, other languages and Selenium/Robot runners are not included.
- The managed browser targets one public HTTPS staging origin on port 443. External SSO, private network hosts, CAPTCHAs and flows requiring 2FA or third-party sites may block inspection. Inspection currently supports navigation, fill, submit, click and verification. The repository archive limit is 100 MiB and 50,000 entries, without links. The inventory scans tracked paths but sends bounded excerpts to the configured model.
- The runner checks literal locators and common unsafe edits, runs relevant checks and allows at most two repairs. All generated PRs start as drafts, whether the checks pass or an assertion fails reproducibly. The job and PR show the actual test result. These checks cannot prove the generated test faithfully covers every intention. Human review and trusted CI remain essential.
- Use only with approved repositories, staging data and model providers. Generated code and existing tests can see the test account. Docker socket access gives the trusted worker and dispatcher substantial host privileges. This local MVP is not a hardened public multi-tenant service. See the [operations guide](docs/operations.md).

## Verification

- `make check`: OpenAPI plus Python tests using uv. Database, browser and image checks skip without their prerequisites.
- `make integration`: builds images, starts disposable PostgreSQL, checks SQL and runs the API-to-PR matrix with real Playwright MCP and Chromium, including new and existing repos. Requires uv, Node 24, npm, installed Chrome (or set PLAYWRIGHT_EXECUTABLE_PATH), Docker and network access to download dependencies. The agent image test runs real Hermes with a local model stub. The additional host Hermes test is optional: set CHECK_HERMES=1 and HERMES_PYTHON to an interpreter installed by packages/hermes/install.sh.
- `make web-test`: install web dependencies, run client unit tests and build Next.js. For mocked browser workflows, run `cd apps/web && npx playwright install chromium && npm run test:ui`.
- The fixtures never create external branches or incur model charges. See [validation coverage](docs/validation.md) for what remains to test against a live integration.

## Reference

| Start here | What it defines |
|---|---|
| [Set up on a new computer](docs/new-system-setup.md) | Install, start the local email-login demo, and verify a first batch |
| [How AutomationAgentic works](docs/how-it-works.md) | Plain-English walkthrough from sign-in to draft PR |
| [Technical architecture](docs/architecture.md) | System diagram, project approval, test generation, deployment and security |
| [OpenAPI 3.1](contracts/openapi.yaml) · [Workflow contracts](contracts/workflow.md) | HTTP requests and responses, internal calls, retries and PR recovery |
| [PostgreSQL 16 schema](database/schema.sql) · [Database checks](database/verify.sql) | Project isolation, approval history, durable jobs and result views |
| [Agent assignments](docs/tasks/README.md) | Lead and eight implementation briefs, ownership, dependencies and acceptance criteria |

## Database map

- **projects:** one owner, numeric GitHub repository and base branch per project. Configuration is separate from credentials. The unique vault reference points to the current credential set.
- **frameworks:** one proposal per successful analysis, identified by project and version. The original proposal stays intact after the owner saves edited rules. The approval trigger prevents a second edit.
- **jobs:** analysis produces a proposal; generation references an approved version in the same project. The dispatcher uses queued rows and expiring leases. This table contains private inputs; do not expose it directly.
- **project_versions** returns the latest proposal and latest approval. Left join it to projects so new projects are visible. **job_results** projects safe job fields and resolves the output version of an analysis. Both views still require owner filtering through projects.

The database enforces relationships, not caller identity. Use separate migration and runtime roles. Grant the runtime only the reads, inserts and column updates needed for the [workflow transactions](contracts/workflow.md#consistency-rules), not table ownership or deletion privileges.

