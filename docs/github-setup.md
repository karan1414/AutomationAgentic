# GitHub sign-in and repository setup

Operators register **one GitHub App per environment**, not a separate OAuth App.
Never reuse development keys or consent in production. Users need a browser,
a permitted GitHub account and write access to a selected repository. They do
not need the CLI, an application token, a personal access token or an AI key.

## 1. Enable sign-in first

1. Pick one origin. For local Compose use `http://127.0.0.1:3030` (not
   localhost interchangeably). For hosted use an HTTPS origin without a path,
   e.g. `https://qa.example.org`. Set `PUBLIC_ORIGIN` to exactly that value.
   The examples below use the hosted origin; substitute yours **everywhere**.
2. In **GitHub → Settings → Developer settings → GitHub Apps → New GitHub App**
   (or the organization's developer settings), choose a unique name, homepage
   `https://qa.example.org` and **Callback URL**
   `https://qa.example.org/api/v1/auth/github/callback`. Enable **Expire user
   authorization tokens**. Leave **Request user authorization (OAuth) during
   installation** and device flow off. Login and installation are separate.
   Leave webhooks inactive for this login-only phase. Start with no write grants.
3. Restrict installation to your account for a personal test repo. To support
   other installation owners, select the appropriate account scope, enforce the
   pilot allowlist, and have each organization approve the install. Registration
   visibility is not workspace authorization.
4. Generate a client secret. Set **client ID** (not numeric App ID) in
   `GITHUB_CLIENT_ID`, secret in `GITHUB_CLIENT_SECRET`, and comma-separated
   **numeric user IDs** in `GITHUB_ALLOWED_USER_IDS`. Verify each identity with
   its owner and GitHub's user record (`https://api.github.com/users/LOGIN`,
   field `id`, not `node_id`). An empty list disables login. Do not use email,
   display names, organization IDs or installation IDs. Keep `ALLOW_LOCAL_BEARER=0`.
5. Run `make init` before editing a new environment; for an existing deployment
   add missing entries from [the template](../.env.example) without regenerating
   keys. Use a secret manager in production. Keep `GITHUB_APP_ENABLED=0`.
   **Before first login**, [migrate and bind existing owners](operations.md#upgrade-and-rollback).
   Start with `make up` or redeploy the services. Click **Continue with GitHub**,
   authorize, refresh and sign out. Verify denial for a non-pilot account.
   This phase does not retain a GitHub OAuth grant or permit repository work.

## 2. Enable repository access on that same App

1. Under **Permissions & events**, grant repository **Metadata: read-only**,
   **Contents: read and write**, **Pull requests: read and write**. No other
   write permissions, workflows, administration or organization permissions.
   Existing installations may need their administrator to accept updated access.
2. Set **Setup URL** to `https://qa.example.org/api/v1/github/setup`.
   Keep the separate OAuth callback unchanged. Leave redirection on unrelated
   installation updates off; use **Refresh access** after managing an installation.
3. Activate webhooks at `https://qa.example.org/api/v1/github/webhook`, with SSL
   verification and a high-entropy secret matching `GITHUB_WEBHOOK_SECRET`.
   Fresh bootstrap generates one; for an existing environment create one in
   a password manager. Ensure GitHub delivers `installation`,
   `installation_repositories` and `github_app_authorization` (automatic
   App events, not necessarily checkboxes). Forward original body bytes and
   GitHub headers; verify a signed ping returns 204 in **Recent deliveries**.
   GitHub cannot reach loopback: use a dedicated HTTPS relay forwarding only
   the webhook path for development, or run the webhook test in staging.
   Without it events cannot proactively disconnect projects; live access is
   still checked before use.
4. Set `GITHUB_APP_SLUG` to the part after `github.com/apps/` (not the full URL).
   Generate a GitHub App **private key**. Store as `app.pem` in a private,
   dedicated directory (`GITHUB_KEY_DIR`, default `.local/github`). Mount it
   read-only **only** in the worker at `/run/aa-github/app.pem`; grant read
   permission to its UID 1001, not all users. Do not paste it into chat,
   environment variables, Docker images, UI settings or the repository.
   The API and trusted worker share OAuth client credentials for serialized
   refresh. Only the API receives the webhook secret.
5. Set `GITHUB_APP_ENABLED=1` and redeploy API and worker together. With Compose,
   `docker compose up -d --wait` applies environment changes. Confirm
   `docker compose exec -T worker test -r /run/aa-github/app.pem`.
   Sign out and back in so GitHub issues an expiring user grant. Keep
   `HERMES_API_KEY`, `HERMES_MODEL` and `HERMES_BASE_URL` on the worker only.
6. Click **New project → Install GitHub App**. Select **Only select
   repositories** and the authorized test repository, never the upstream
   candidate. After a pending request, wait for an admin, then refresh access.
   Already installed? Use **Manage access** to change the selection. Choose the
   account, repo and branch. Set an exact permitted HTTPS staging URL, project
   name and optional test credentials. Click **Connect and analyse**.
   A connection checks permissions without writing a test branch.
7. Review and approve the proposal, then submit a feature. Follow the
   [OrangeHRM release gate](validation.md#orangehrm-release-gate).
   For a lost grant, reauthorize GitHub, then **Reconnect repository** on the
   original project. Removing access does not transfer project ownership.

**Troubleshooting:** a failed setup return is not proof of access. Reopen the
picker to verify current grants. Check the exact browser origin, App slug,
expiring-token setting, account allowlist, private key/clock, organization policies
and pending permission changes. Check GitHub delivery status without copying
payloads or secret headers into logs. A healthy API alone does not verify these.

Provider references: [registration](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/registering-a-github-app),
[web flow](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-a-user-access-token-for-a-github-app),
[installer verification](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/about-the-setup-url),
[discovery](https://docs.github.com/en/rest/apps/installations),
[installation tokens](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app),
[webhook events](https://docs.github.com/en/webhooks/webhook-events-and-payloads).
