# Agent 2 — FastAPI and PostgreSQL

**Own:** apps/api/, packages/store/ and database/. Implement every [HTTP operation](../../contracts/openapi.yaml) and [consistency rule](../../contracts/workflow.md#consistency-rules). Use the lead's fake adapters until GitHub and vault integration are ready.

1. Implement JWT verification, owner-filtered reads and writes, pagination and the shared error envelope. Normalise input, reject unsupported stack/profile combinations and validate staging policy. Verify repository access before recording the project.
2. Store only the vault reference. Implement safe create retries, replacement and cleanup on rollback. Map the SQL views to response objects, omitting nulls and internal columns.
3. Implement transactional enqueue, proposal creation, approval, version pinning, worker claims, renewals, fenced updates, expiry and terminal writes. Expose these through storage methods to the worker and dispatcher; do not rely on Redis as the source of truth.

**Done when:** database checks and HTTP contract tests pass. Race two approvals, same-key submissions and two lease claims. Confirm a foreign owner receives 404, a stale lease cannot finish and a new approval never changes queued work.
