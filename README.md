# AutomationAgentic

Turn a Gherkin feature or a plain-English test case into a Playwright TypeScript pull request. Hermes analyses the current repository and proposes code, Playwright MCP checks the staging UI, and an isolated runner verifies the change. The backend controls approval and publication. Nothing merges automatically.

## Run locally

Requires Docker with Compose v2, Make and Python 3 on a trusted development machine. Start Docker first. No local Hermes installation is needed. The first build downloads the pinned Hermes revision, Playwright, Node and Python dependencies.

1. Run `make init` in this directory. It creates a private `.env` once. Keep the credentials and vault key it generates; replacing them can break access to existing data.
2. Edit `.env` for live use. Set `STAGING_HOSTS` to comma-separated exact hostnames (not URLs), `HERMES_MODEL` to your provider's model ID, and `HERMES_API_KEY` to that provider's key. Change `HERMES_BASE_URL` if needed. Use an HTTPS Chat Completions-compatible endpoint and a model that returns structured JSON. Without these values you can sign in, but cannot complete live onboarding and generation.
3. Run `make up`, then `make token OWNER=local`. Paste the one-hour **application token** into [the local workspace](http://127.0.0.1:3030). Reuse the same owner name when renewing. The browser forgets the token on refresh or sign-out. The GitHub token is separate.
4. Connect an authorised GitHub.com repository. Use a fine-grained user token for that repository with Contents and Pull requests read/write. Start with a designated test repository, a branch with at least one commit and a low-privilege staging account. Check what CI will execute on new branches. Read access does not guarantee permission to publish.
5. Review the proposed rules and any scan exclusions. Edit and approve once. Submit a test case with an explicit outcome or upload a UTF-8 feature. Review the job status and PR link. A new analysis creates a draft and leaves existing approval active until replaced.

Example input: **Sign in using the staging account. Verify that the Dashboard heading appears.** Do not put credentials in test requests or rules.

## What runs

- Next.js on loopback port 3030 proxies the API to FastAPI. Override `WEB_PORT` if needed. PostgreSQL stores project rules and job state. A dispatcher sends queued IDs through Redis to Celery. Restarts recover queued work and expired leases. Compose keeps processes running while Docker and the host are awake.
- Each job pins its approved rules and base commit. A new Docker sandbox per intelligence stage invokes the Hermes adapter with tools disabled. A typed controller executes browser actions via Playwright MCP; the LLM does not get an unrestricted shell. The runner uses another container. Only the trusted GitHub adapter can create a branch or PR.
- The default managed Chromium MCP needs no token. Optional `MCP_SERVERS=qa=https://mcp.example.org/mcp` registers a named Playwright Streamable HTTP endpoint. Choose it in the project form and supply its optional bearer token there. Only register trusted endpoints with their own site restrictions and isolated sessions: a remote browser receives page interactions and staging credentials.
- Use `docker compose up -d --wait` after editing environment values. Use `make up` after source changes. Check `docker compose ps` and `docker compose logs --tail 50 worker dispatcher`. Run `make down` to stop while retaining database and vault volumes. For continuous operation deploy on an always-on, dedicated Docker host.

## MVP limits

- GitHub.com, root npm Playwright Test suites, TypeScript, Chromium, and new suites in repositories without package metadata. Existing projects need a working root package-lock.json. Monorepos, custom build steps, other languages and Selenium/Robot runners are not included.
- The managed browser targets one public HTTPS staging origin on port 443. External SSO, private network hosts, CAPTCHAs and flows requiring 2FA or third-party sites may block inspection. Inspection currently supports navigation, fill, submit, click and verification. The repository archive limit is 100 MiB and 50,000 entries, without links. The inventory scans tracked paths but sends bounded excerpts to the configured model.
- The runner checks literal locators and common unsafe edits, runs relevant checks and allows at most two repairs. A reproducible assertion failure can produce a draft PR. These checks cannot prove the generated test faithfully covers every intention. Human review and trusted CI remain essential.
- Use only with approved repositories, staging data and model providers. Generated code and existing tests can see the test account. Docker socket access gives the trusted worker and dispatcher substantial host privileges. This local MVP is not a hardened public multi-tenant service. See the [operations guide](docs/operations.md).

## Verification

- `make check`: OpenAPI plus Python tests using uv. Database, browser and image checks skip without their prerequisites.
- `make integration`: builds images, starts disposable PostgreSQL, checks SQL and runs the API-to-PR matrix with real Playwright MCP and Chromium, including new and existing repos. Requires uv, Node 24, npm, installed Chrome (or set PLAYWRIGHT_EXECUTABLE_PATH), Docker and network access to download dependencies. The agent image test runs real Hermes with a local model stub. The additional host Hermes test is optional: set CHECK_HERMES=1 and HERMES_PYTHON to an interpreter installed by packages/hermes/install.sh.
- `make web-test`: install web dependencies, run client unit tests and build Next.js. For mocked browser workflows, run `cd apps/web && npx playwright install chromium && npm run test:ui`.
- The fixtures never create external branches or incur model charges. See [validation coverage](docs/validation.md) for what remains to test against a live integration.

## Reference

| Start here | What it defines |
|---|---|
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

