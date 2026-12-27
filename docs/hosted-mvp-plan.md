# Hosted AutomationAgentic MVP — implementation plan

**Target workflow:** Sign in by email and connect a repository → analyze and approve → upload and verify → review and create one draft GitHub PR. Each step can be resumed. Generating or retrying a test never creates a branch or PR. If any uploaded file is blocked, nothing in the batch can be published.

Use the existing Next.js UI, FastAPI API, PostgreSQL, encrypted vault, and job workers. Build the web and API workflow first; MCP is out of scope for this release.

## Stage 1 — Sign in and connect

1. **Add passwordless email sign-in.** A colleague enters their email address, receives a short-lived, one-time sign-in link, and lands on Projects after clicking it. Use a managed email identity provider for link delivery and verification. Invite or allowlist pilot email addresses, rate-limit link requests, and avoid revealing whether an address is registered. Verify the provider identity server-side and map its stable ID to a project owner; use the verified email for invitations, not as the ownership key. Reuse the current owner-scoped API and secure session pattern where possible. Serve over HTTPS and disable local demo, terminal-token, and GitHub sign-in routes for the hosted pilot.
2. **Connect GitHub separately, without a GitHub App.** After email sign-in, the user enters an authorized repository URL and base branch, then saves a [fine-grained GitHub token](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens) scoped to that repository, with Contents and Pull requests set to read/write. Reuse the existing token adapter behind a hosted, owner-scoped connection flow; do not expose the no-login demo paths. Validate the repository and branch without writing to GitHub, and show connection status and a token replacement option. Use a repository that pilot colleagues can authorize with their own tokens.
3. **Add project-level AI settings.** Offer OpenAI (API key and model) and [Azure OpenAI v1](https://learn.microsoft.com/en-us/azure/ai-foundry/foundry-models/how-to/use-chat-completions) (resource endpoint, API key, and deployment name). Add **Test connection** with a small bounded model request. Show actionable errors for invalid keys, deployments, or endpoints without returning provider payloads. Check allowed Azure endpoints server-side and restrict network access for the connection test and worker.
4. **Store secrets separately from settings.** Save GitHub tokens and AI keys in the [encrypted vault](../packages/runtime/vault.py); return only non-secret settings and connection status. Keep API reads, changes, and jobs scoped to the signed-in owner. Use the GitHub token only in the repository adapter. Resolve AI settings for each isolated inference job instead of changing process-wide settings. Keep both secrets out of prompts, logs, and test runners. Do not silently fall back to the operator's AI key in hosted mode.

**Done when:** Two colleagues can sign in by email and connect GitHub independently, without a GitHub App. Expired or reused links cannot sign anyone in. Neither colleague can access the other's settings or projects. Both AI providers pass a live connection check with pilot credentials. A rejected credential replacement does not overwrite a working one.

## Stage 2 — Analyze and approve

1. **Reuse the analysis job and versioned approval.** Start analysis only after repository and AI access are ready. Capture the repository commit. Return structured findings—framework, test folders, reusable helpers, and conflicts—alongside proposed rules that follow the existing test restrictions.
2. **Build the editor.** Show findings and the original proposal alongside editable rules. **Approve and continue** saves the user's version. Reanalysis creates a new proposal and preserves the existing approval and job history.
3. **Enforce the gate in the API.** Require an approved framework before accepting a batch and pin its version to that batch. Freeze the rules used by a batch even if a newer version is later approved.

**Done when:** A user can edit, approve, reload, and resume. Unapproved projects cannot generate tests through either the UI or the API.

## Stage 3 — Upload and verify a batch

1. **Build the upload step.** Accept one or more UTF-8 Gherkin or plain-text test case files. Check allowed types, emptiness, duplicate names, file count, and total size. Keep filenames and per-file state. Collect the staging URL and test account separately from file contents; use the vault, approved staging hosts, and masked replacement fields.
2. **Add persisted batches and per-file results.** Use an additive migration and extend the [API contract](../contracts/openapi.yaml). Store the project, pinned rules and commit, uploaded inputs, sanitized verification results, and immutable review artifact. Meter queued work per owner and by batch size. Keep the existing job status pattern so progress survives refreshes and worker restarts.
3. **Verify coverage and the combined patch.** Track each requested scenario back to its file and generated test. Report invalid input, missing coverage, conflicting file edits, and verification errors explicitly. Run the combined patch on the pinned checkout to catch conflicts between files. **Any blocked or unverified file blocks the entire batch**, even if other files pass. Preserve the existing distinction between an unverified run and a reproducible assertion failure: if such a failure is eligible for draft review, label it clearly and never report it as passed.
4. **Separate verification from publication.** Change the [worker flow](../apps/worker/flow.py) to save the verified patch, results, and a digest identifying the exact review artifact, then stop at **Ready for review**. Hosted generation must not call the GitHub publisher, including through the legacy generation endpoint. Enforce this before enabling hosted batch uploads.

**Done when:** A two-file batch produces per-file results and one reviewable patch with no GitHub writes. If one file is blocked or missing coverage, the batch cannot be published, even by a direct API call.

## Stage 4 — Review and create the draft PR

1. **Build the read-only IDE view.** Show a changed-file tree, side-by-side diff with line numbers, per-file results, and verification details. Load the saved artifact, not newly generated code. Show blocked batches with their reasons and no active publish button.
2. **Add an explicit publish action.** **Create draft PR** submits an authenticated request for that batch and its reviewed digest. Recheck project ownership, the saved token's access to the exact repository and branch, and the verification state on the server. If GitHub rejects a write, show a reconnect or permissions error; read access alone does not prove write access. If the base branch has moved, require re-verification and a fresh review; do not silently rebase or regenerate. If the base moves after a PR is created, flag the need to re-verify before marking it ready.
3. **Reuse draft creation and recovery.** Publish the exact saved patch, with one stable branch per batch. Fence concurrent requests and reuse the existing GitHub recovery logic after a lost response so double-clicks and retries return the same PR. Show the draft link or an actionable error; never merge automatically.

**Done when:** No branch or PR exists before the button is clicked. The draft's diff matches the reviewed artifact, and duplicate or interrupted requests do not create another PR. Revoked GitHub access and stale base commits stop publication cleanly.

## Hosted pilot gate

- Deploy migrations against a copy of existing data first. Keep prior rules and run records; never assign existing projects to a colleague based on an email match.
- Pilot with two invited email accounts and an authorized test repository. Run a passing OrangeHRM batch, a mixed batch that blocks, a cross-user access attempt, a revoked-token case, and a publish retry after a lost response. Verify OpenAI and Azure OpenAI using separate project configurations.
- Run the worker on private, dedicated Docker infrastructure. Start with bounded worker concurrency and per-user job limits; monitor queue wait, provider errors, and duplicate-publication recovery before expanding access.
