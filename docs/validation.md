# MVP verification and remaining live checks

The local release checks use synthetic accounts. No real branch, pull request or merge was created.

| Area | Evidence | Boundary |
|---|---|---|
| HTTP and database | [Contract checks](../contracts/verify.py), [SQL fixtures](../database/verify.sql), [API tests](../apps/api/tests/test_api.py) | Real PostgreSQL 16; synthetic identity and repository credentials |
| Pipeline | [Acceptance matrix](../tests/acceptance/test_pipeline.py) | Real API, database, encrypted vault, seeded Git repositories, workflow, retrieval, Playwright MCP, Docker and Chromium. Model replies and GitHub HTTP are scripted. The fixture login site runs on loopback. |
| Agent image | [Container tests](../tests/acceptance/test_agent_image.py) | Real isolated Hermes subprocess with a local streaming provider; no test of a paid provider's output quality |
| Safety | [Verification](../packages/verification/test_checks.py) and [sandbox checks](../packages/runtime/test_security.py) | Includes rejected edits, missing test results, denied egress, token encryption and workspace isolation; not a security audit |
| Publication | [GitHub tests](../packages/github/test_github.py) | Simulated dropped replies, identity checks, conflicting branches and closed PRs; no live GitHub writes |
| Web | [Client tests](../apps/web/tests/api.test.mjs) and [browser flows](../apps/web/tests/workspace.spec.ts) | Browser tests mock API responses. Production build and sign-in through the local Compose proxy checked separately. |
| Background processing | Compose startup, Redis delivery, worker sandbox launch and [lease recovery tests](../apps/api/tests/test_api.py) | The pipeline matrix invokes the worker directly. Separate tests exercise duplicate delivery and lease expiration, not a production outage. |

For the first live validation, use two explicitly designated repositories and an approved staging site. Set the actual provider settings as described in the [quick start](../README.md). Use the same login scenario on a README-only branch and a branch with an existing login helper. Review the proposed rules and approve an edit. Test both input types. Confirm the second run uses the approved rules without asking again, reuses the helper where available, passes from a clean checkout, records the correct commit and creates a single reviewable PR per new request. Verify no automatic merge or leaked credential. Repeat with a deliberate staging discrepancy and expect a draft or a precise block, never an altered expectation.

Live provider quality, the user's repository permissions, staging access, any optional remote MCP profile, and recovery after an actual external write still need validation in the target environment.

## Local deployment checks

The Compose web login was exercised through the production Next.js proxy with a locally issued JWT. The worker received a Redis task, launched a sandbox without a host mount, and answered a Celery ping. A disposable PostgreSQL dump/restore preserved approval v2 and a historical job pinned to v1. The runtime database role could perform normal workflow writes but could not overwrite a project's MCP profile. These checks do not certify a production deployment or restore external credentials.
