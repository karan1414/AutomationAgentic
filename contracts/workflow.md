# Workflow and module contracts

[OpenAPI 3.1](openapi.yaml) defines the HTTP payloads. This document defines behaviour shared by the UI, API and worker. Field names refer to the [PostgreSQL schema](../database/schema.sql). Omit missing response fields, including SQL nulls.

## HTTP sequence

All paths start with `/api/v1`. Use `Authorization: Bearer <app JWT>`, not the GitHub token. Each POST takes a fresh UUID in `Idempotency-Key` per user intent. Examples of complete request bodies are in OpenAPI.

| Step | Operation | Result |
|---|---|---|
| Discover choices | GET /capabilities | 200; show only returned stack/profile combinations |
| Connect | POST /projects | 201; save project ID, then submit analysis |
| Find or reopen | GET /projects · GET /projects/{project_id} | 200; latest_version includes drafts, active_version is approved |
| Rotate credentials | PUT /projects/{project_id}/credentials | 204; validate the whole replacement before switching vault reference |
| Analyse | POST /projects/{project_id}/jobs with `{"kind":"analysis"}` | 202; poll the returned job ID |
| Review | GET /projects/{project_id}/frameworks/{version} | 200; use the successful analysis job's framework_version |
| Approve | PUT /projects/{project_id}/frameworks/{version}/approval with `{"rules":"Use the existing login helper."}` | 200; send the entire final text, not a patch |
| Generate | POST /projects/{project_id}/jobs with `{"kind":"generation","input_type":"test_case","input_text":"Sign in. Expect Dashboard."}` | 202; includes pinned framework_version |
| Track | GET /projects/{project_id}/jobs/{job_id} · GET /projects/{project_id}/jobs | 200; follow stage, then display summary and PR if present |

Lists page by `(created_at, id)` descending, 25 at a time. Bind opaque cursors to owner and collection. Reject invalid cursors with 422. Poll active jobs with backoff; stop on terminal states. For blocked jobs, display the question or remedy and submit corrected input with a new key.

**HTTP errors:** 401 unauthenticated; 403 access_denied for integration refusal; 404 not_found for unknown or inaccessible records; 409 project_exists, approval_required, stale_version, analysis_active or key_conflict; 422 invalid_input, unsupported_stack, invalid_mcp or missing_base_commit; 429 rate_limited; 503 unavailable; 500 internal_error. Return the documented Error envelope, not framework validation traces. A persisted job failure is a 200 GET with a job error_code, not an HTTP transport failure.

## Consistency rules

- **Replay:** scope project creation keys by owner and job keys by project. Compare a server-keyed HMAC-SHA256 of canonical request JSON, including write-only fields. Protect the key separately. After authorisation, check replays before current approval or activity checks. Same key and digest returns the existing resource; different digest returns 409. Resolve concurrent unique conflicts by reading the winner. Clean up unused vault entries if persistence fails.
- **Analysis:** allow one queued/running analysis per project. In one transaction lock the project, fence the worker lease, finish the analysis with its source SHA, then insert version `max(version)+1` (start at 1). Roll back both on failure. The job_results view joins the resulting version for analysis; jobs.framework_version is for generation inputs only.
- **Approval:** lock the owned project row. An identical already-approved PUT is a no-op. Otherwise require the latest unapproved proposal and write approved_rules, approved_by and approved_at together. Never edit the approved text in place. A new proposal requires a fresh analysis.
- **Generation:** under the same project lock, read active_version and persist it with the input and queued job. Reject missing approval. A newer draft does not block generation. Reload the pinned rules, not the latest rules, on every attempt. A material incompatibility with the current checkout blocks the job with repo_changed.
- **Dequeue:** after commit, the dispatcher sends only the job ID. Periodically redispatch queued rows so a broker outage cannot lose work. Claim by conditional update from queued to running, assigning a random lease_id, expiry and incremented attempts. Duplicate claims do nothing. Renew during work; guard every update by job ID, running status, lease ID and unexpired lease. Requeue expired leases atomically, clearing lease fields. Suggested defaults: 60-second lease, heartbeat every 15 seconds, three worker attempts and a 30-minute overall deadline. Record timeout on exhaustion after reconciling any pending publication.
- **Finish:** clear both lease fields and set finished_at with the terminal status. A user-corrected job is a new intent. A worker retry reuses the same base SHA, branch and repair count. Do not reset repairs when requeuing.

## Worker interfaces

These are internal calls, not public endpoints. The lead owns their typed definitions. A job context carries job ID, project ID, lease ID, deadline and a scoped workspace handle. Keep secrets out of serialised data. Each adapter returns a typed result or a documented job error with a safe summary.

| Owner | Call | Output and invariant |
|---|---|---|
| 3 | verifyRepo(url, branch?, credential handle) | Canonical repo ID, URL, resolved branch and observed access. No writes. |
| 3 | checkout(context, repo ID, branch, pinned SHA?) | Clean snapshot and SHA. Persist SHA before further work. |
| 4 | analyse(snapshot, stack) | Proposal text with evidence, recommendations and scan exclusions. No edits. |
| 4 | retrieve(snapshot, approved rules, input) | Relevant paths, symbols, signatures and usage examples from this SHA. |
| 5 | inspect(input, staging session, MCP profile, reuse candidates) | Scenario steps, original expected outcomes and verified locator evidence per step. |
| 5 | generate(snapshot, rules, candidates, evidence, prior diff?, diagnostics?) | Proposed patch, reused symbols and scenario-to-test mapping. Repair calls retain original expectations. |
| 6 | verify(snapshot, patch, mapping, runner profile) | Validated patch digest, checks run, counts, redacted diagnostics and decision: pass, repair, draft, block or fail. |
| 3 | publish(context, repo ID, base SHA, validated patch, verification report) | Commit SHA, PR URL and draft flag; reconcile retries before writing. |

Analysis follows **pending → checkout → analyse**. Generation follows **pending → checkout → retrieve → inspect → generate → verify → publish**. A repair increments repairs before returning to generate; never exceed two. A retried attempt may repeat earlier stages against the same SHA. These are worker stages, not separate queues.

## Publication and recovery

Always request a draft PR, regardless of test result. Never fall back to a regular PR. Verify draft status on creation and recovery. Use branch `automation/<job UUID>` and a job marker in the PR body. Before side effects, serialise publication by job, verify the live lease, target repository, branch and patch digest. Use a trusted clean checkout, never the test runner's working tree. Save the intended commit SHA and test result before pushing. Push without force. On retry, check the remote ref and search PRs in **all** states for the exact head, base, marker and commit. Reuse a matching PR even after a lost response; do not reopen a closed one. If only the matching branch exists, create its missing PR. Stop on divergent refs. If no push occurred and the prepared commit is lost, reverify a rebuilt patch before publishing. Reconcile ambiguous GitHub responses rather than blindly creating again.

| Terminal status | Required outcome |
|---|---|
| succeeded | Analysis: saved proposal. Generation: checks passed, matching commit and draft PR recorded. |
| draft_pr | Generation only. Safe failing test, redacted failure explanation, failed result and draft PR. If draft creation is unavailable, report publication_failed instead of opening a regular PR. |
| blocked | Action needed: needs_input, access_denied, repo_changed, locator_unverified or unsafe_change. Give a precise remedy. |
| failed | Unrecoverable or exhausted failure: mcp_unavailable, timeout, verification_failed, publication_failed or internal_error. Report last known stage and safe cause. |

For blocked/failed outcomes never claim a PR was created. If publication is uncertain, include the branch and reconciliation instructions in the safe summary. A missing runner, skipped scenario or zero executed tests is not a pass. The release suite must exercise each terminal path.
