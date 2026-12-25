# AutomationAgentic: GitHub sign-in and repository access

**Proposed delivery: two releases.** Release 1 removes the terminal from sign-in. Release 2 removes personal access tokens from project setup. Use one GitHub App registration per environment: its OAuth web flow identifies the person, while installation on selected repositories grants separate access to code. Signing in must not automatically install the app or give access to another user's projects.

**Target demo:** Continue with GitHub → New project → Install or select GitHub App → choose repository and branch → enter staging details → Connect and analyse → approve rules → generate test → review draft PR. Returning users go straight to their projects while their session is valid.

## Release 1 — Sign in and stay signed in

### 1. Establish identity and migrate safely

- Register separate development and hosted GitHub Apps. Configure a fixed public origin and the exact callback at `/api/v1/auth/github/callback`. Initially request no repository write access. Keep the client secret in the API's deployment secrets. Set an explicit list of permitted GitHub user IDs for the pilot, since jobs spend operator-funded model credits.
- Add versioned migrations for existing databases as well as the [fresh schema](../database/schema.sql) and [runtime grants](../infra/init-db.sh). Test against both an empty database and a restored populated copy. Do not recreate the data volume.
- Add users with a unique numeric GitHub user ID, an immutable unique text owner key, display login, status and timestamps. Use the existing PostgreSQL owner filters in [Store](../packages/store/__init__.py). A username change must not change ownership.
- For new accounts, derive the key from the verified GitHub ID in a distinct namespace. For legacy projects, allow an operator to explicitly bind a verified ID to an existing owner key before first sign-in. Reject collisions. Never give the first login the local owner's projects or match on email. Keep historical approval records unchanged; the framework trigger checks the owner key.

### 2. Implement browser authentication in FastAPI

- Add `GET /api/v1/auth/github/start` and the callback in [the API](../apps/api/main.py). Generate a short-lived, single-use state bound to the initiating browser and a PKCE S256 challenge. Keep the verifier server-side. Validate state, expiry and browser binding before exchanging the code. Resolve identity with GitHub's authenticated user endpoint. Redirect only to a fixed local route. Discard the GitHub token after identity lookup in release 1.
- Replace hosted [bearer authentication](../apps/api/security.py) with an opaque, randomly generated session. Store only its digest, user reference, creation, last activity, absolute expiry and revocation in PostgreSQL. Suggested defaults: 8 hours idle, 7 days maximum. Rotate on sign-in; reject disabled users and expired or revoked sessions. Remove expired rows periodically.
- Use a host-only `__Host-aa_session` cookie with `Secure; HttpOnly; SameSite=Lax; Path=/` over HTTPS. Use local HTTPS or a separate loopback-only development cookie. Never infer production settings from an untrusted Host header.
- Add `GET /api/v1/auth/session` for the display identity and a session-bound CSRF token, and `POST /api/v1/auth/logout` to revoke the session and clear the cookie. Require the expected Origin and CSRF header on cookie-authenticated mutations, including logout. Keep session responses uncached and redact callback queries, cookies and authorization headers from logs.

### 3. Switch the UI and verify the first release

- Replace the application-token field in [the sign-in page](../apps/web/src/app/page.tsx) with **Continue with GitHub**. Navigate the browser to the start endpoint. Restore the session on page load and provide explicit sign-out, cancellation and expired-session states.
- Change [the API client](../apps/web/src/api.ts) from omitted cookies and bearer headers to same-origin cookies and the CSRF header. Preserve existing request IDs on retries. Verify cookies and redirects through the [Next.js proxy](../apps/web/next.config.mjs) and hosted TLS proxy. Update [OpenAPI](../contracts/openapi.yaml), regenerate client types and update tests in each release.
- Keep personal repository tokens temporarily in the existing project form. Keep terminal-issued tokens only in an explicitly enabled local development mode; hosted mode must reject them.

**Release gate:** Sign in without a terminal, refresh, reopen a project, sign out, and verify the old cookie fails. Test denied consent, forged/reused state, missing CSRF header, disabled users, owner isolation, and unchanged legacy rules and job history. A second account must not be able to read or approve the first account's project even with a known project ID.

## Release 2 — Choose repositories without entering tokens

### 4. Add installation and repository selection

- Configure the GitHub App for repository metadata read, Contents read/write and Pull requests read/write. Do not request administration or workflow writes. Configure a setup return URL, signed webhooks and a private key available only to the trusted token issuer. Explain organization approval and permission upgrades in the UI.
- Use a GitHub App user token for discovery. Prompt for renewed authorization when needed. Store expiring user and refresh tokens only in an encrypted server-side vault, linked to the verified user; serialize refresh and atomically replace rotated credentials. Keep the browser session independent. If authorization is revoked, require reconnection.
- Add authenticated endpoints for installations, repositories and branches under `/api/v1/github/`. Paginate results. In [New project](../apps/web/src/app/settings.tsx), show **Install GitHub App** or **Manage access**, then a repository picker and default branch. Offer a clear pending-admin state. Bind the installation return to the initiating session and verify access with GitHub; never trust a returned installation ID alone.
- Accept numeric installation and repository IDs plus branch, not a client-supplied token. Recheck that the signed-in user can write to the chosen repository and the app installation covers it with the required grants. Resolve canonical URL and branch on the server. Store the installation ID with the existing project repository ID and owner key. Preserve the existing per-owner uniqueness rule. App installation alone must not confer access to other users' project data.

### 5. Replace personal tokens in background jobs

- Separate user identity checks from repository checks in [the GitHub adapter](../packages/github/__init__.py). Installation tokens cannot use the existing unconditional user lookup. Before checkout and publication, revalidate the project owner's current access and the installation's repository grant. Fail closed on removal, suspension, transfer or insufficient rights.
- In [worker dependencies](../apps/worker/main.py), obtain a short-lived installation token restricted to the pinned repository, with read permissions for checkout and write permissions only for publication. Renew before expiry, including on recovery. Keep user tokens, app keys and installation tokens out of the runner, model prompts, job payloads and logs. Preserve commit pinning, draft-only publication, branch checks and duplicate-PR recovery.
- Verify signed installation, repository-selection and authorization-revocation webhooks against the raw request body. Deduplicate deliveries, mark affected connections unavailable and provide a reconnect path. Recheck access at use time even if a webhook was missed.
- Migrate existing projects individually: verify the installation matches the same numeric repository, pause or drain active jobs, and switch credentials atomically. Preserve staging credentials and optional MCP secrets in the [vault](../packages/runtime/vault.py). Retire old token references after successful cutover; ask token owners to revoke obsolete personal tokens. Remove the GitHub token field from creation and credential replacement, including API validation. Permit projects without staging secrets.

**Release gate:** Test forged installation IDs, read-only users, inaccessible repositories, expired tokens, revoked grants, duplicate webhooks and interrupted publication. Then use the hosted UI with the authorized OrangeHRM repository: select main, approve the framework, upload the login feature, verify helper reuse and confirm one draft PR for the job. Test both passing and reproducibly failing paths with controlled fixtures. Confirm no PR for blocked jobs. No terminal or manually pasted GitHub token is needed.

## Hosting and rollout

- Keep [Hermes configuration](../packages/runtime/intelligence.py) operator-managed. Inject the model key only into the trusted worker and the isolated inference process that needs it. Do not expose it in the browser, project settings, database or test runner. Apply per-user rate, concurrency and spend limits before expanding access.
- Pilot on HTTPS with two accounts and a designated test repository. Isolate Docker execution from the public web/API host, retain exact staging allowlists and follow the [operations guide](operations.md). Monitor sign-in failures, reconnects, authorization blocks, job costs and duplicate PRs without logging secrets.
- Deploy additive migrations first. Enable browser login and installation-based projects independently. Back up PostgreSQL and the encrypted vault together. On rollback, stop new connections, drain jobs and disable the affected feature. Never silently restore a revoked personal token, enable terminal authentication publicly or discard project history.

## GitHub references

- [GitHub App OAuth flow, PKCE and user access](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-a-user-access-token-for-a-github-app)
- [User token refresh and rotation](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/refreshing-user-access-tokens)
- [Installation and repository discovery](https://docs.github.com/en/rest/apps/installations)
- [Repository-scoped installation tokens](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app)
