# Hosted pilot: connect, analyze, verify and publish

The hosted pilot supports email sign-in, connecting a GitHub repository, reviewing framework rules, verifying a batch of test files, and creating a draft PR after review. Hosted verification never writes to GitHub. Local demo and older GitHub sign-in deployments remain available in their own modes.

## Try email sign-in locally

1. Run `make login-demo` with Docker running. This starts local Supabase Auth and a Mailpit test inbox. It does not deploy a cloud project, send external email, or replace the existing application database or environment file.
2. Open [the local app](http://127.0.0.1:3030) and request a link for `demo@example.test`. Open the latest message in [the local inbox](http://127.0.0.1:8025) and click its confirmation link in the same browser. For the second-account check, use `second@example.test` in a different browser profile. Use `127.0.0.1` for the app, not `localhost`, so the login cookie follows the callback.
3. The [repository and staging setup](#connect-the-first-project) still applies to a real batch. Sign-in demo projects use separate owners from the no-login demo. To return to the previous mode, run `docker compose up -d --wait api worker dispatcher web` using the normal environment.

## Configure email sign-in

1. Create a [Supabase Auth](https://supabase.com/docs/guides/auth/auth-email-passwordless) project for the pilot. Enable email sign-in and keep the standard confirmation and magic-link templates that use Supabase's confirmation URL. Set the site URL to the hosted UI's HTTPS origin, and add its exact `/api/v1/auth/email/callback` URL to the allowed redirects. Configure SMTP for delivery to colleagues. Because the app only requests sign-in links for invited addresses, Supabase can create those users on their first request.
2. Set the following on the hosted deployment. Use the **publishable** project key (or legacy anon key), not a service-role key. Keep existing database and vault settings.

   ```dotenv
   PUBLIC_ORIGIN=https://your-pilot.example.org
   EMAIL_AUTH_URL=https://your-project.supabase.co
   EMAIL_AUTH_KEY=your-publishable-key
   EMAIL_ALLOWED_USERS=alice@example.org,bob@example.org
   LOCAL_DEMO=0
   ALLOW_LOCAL_BEARER=0
   GITHUB_APP_ENABLED=0
   ```

3. Keep the UI and FastAPI routes on the same public HTTPS origin. Do not log the sign-in callback query string at the HTTPS proxy. Run the app's normal build and database migration (`make up` for Compose), then open that origin and request a link. Open it in the same browser within ten minutes. Sign in as two invited colleagues and verify that neither can access the other's projects. The app does not transfer projects from the local demo or legacy GitHub identities based on email.

## Connect the first project

1. Click **New project**. Enter an authorized GitHub repository URL, optional base branch, and a fine-grained token scoped to that repository with **Contents** and **Pull requests** read/write. If a colleague cannot scope their token to the shared test repository, use an approved repository they can authorize with their own token.
2. Select **OpenAI** and enter an API key and model, or select **Azure OpenAI** and enter the HTTPS resource URL (`https://<resource>.openai.azure.com`), deployment name, and API key. Use **Test AI connection** before saving. **Connect project** verifies both connections before saving. GitHub write permissions are not exercised during setup.
3. From the project, use **GitHub access** or **AI settings** to replace a credential. A rejected replacement leaves the previous connection intact. You can start **Analyse repository** using that project's AI settings. No staging URL or credentials are required for repository analysis.

## Review and approve framework rules

1. Click **Analyse repository** and wait for the proposal. Check the analyzed commit, detected framework, test folders, reusable helpers and any conflicts. **Scan coverage** shows how much of the repository fit in the analysis.
2. Edit **Framework rules**, then click **Approve and continue**. The original proposal remains available separately from your edits. Reloading the project shows the saved rules.
3. **Reanalyse repository** creates a new proposal. Your previous approval stays active until you approve the new version. Older proposals remain accessible in **Run history**.

## Upload and verify a batch

1. Set `STAGING_HOSTS` to the exact approved test hostnames on both the API and worker. Compose passes the same value to both. Do not use a production account or site.
2. After approving rules, select up to five UTF-8 `.feature` or `.txt` files (200 KB total; unique filenames). In a text file, put the steps first, then list each outcome on its own `Expected:` line. Use explicit UI text or a named heading, such as `Expected: The Dashboard heading is visible.` An outcome that cannot be tied to a supported literal Playwright assertion blocks the batch. Keep credentials out of the files.
3. Enter the HTTPS staging URL and, if needed, the test username and password. Select **Verify batch**. Staging settings are stored in the encrypted vault for that batch; they do not replace the project's GitHub or AI credentials.
4. Open **Batch history** for each file's result. If a file is blocked, coverage is missing, or the combined patch cannot be verified, the entire batch is blocked. **Ready for review** means a verified patch was saved. If the tests reproduced an assertion failure, the batch is identified as not passed. No branch or PR is created.

## Review and create a draft pull request

1. In **Batch history**, select **Review changes** for a ready batch. Use the file tree to inspect the read-only diff and check the verification results.
2. Select **Create draft PR**. Only this action queues a GitHub write. Leave the page or reload if needed; **Batch history** shows the status and link once the draft is created. The app neither marks the PR ready nor merges it.
3. If GitHub rejects the write, update **GitHub access** and retry from the same review. A retry uses the same batch branch. If the base branch moved, upload and verify a new batch, then review that result. Reopen an existing draft's review to check whether its base has moved before marking it ready on GitHub.

## Private pilot release checklist

Before inviting either tester, restore a backup into an isolated copy of the intended pilot database. Run the migrations twice and compare owner, approval, batch, and draft PR link records with the original. Confirm you can restore the database and matching vault together without affecting the source. The disposable fixture rehearsal is useful CI evidence but does not replace this check on pilot data.

Use an invite-only HTTPS origin and verify email delivery in each invited user's browser. Run the worker on dedicated private execution infrastructure, with the Docker socket unavailable to the public API, web process, and test containers. Keep PostgreSQL, Redis, and vault storage private; give test accounts and repository tokens access only to the approved staging assets. Keep initial worker concurrency and per-owner limits low.

From the application environment, run `python -m apps.worker.pilot_health` from an external monitor. The command reports queue age, recent inference-stage failures, and pending or failed PR recovery as JSON; nonzero exit means the monitor should alert. Set `PILOT_ALERT_QUEUE_SECONDS`, `PILOT_ALERT_INFERENCE_FAILURES`, `PILOT_ALERT_RECOVERY_PENDING`, and `PILOT_ALERT_PUBLICATION_FAILURES` to pilot thresholds if needed. Also alert on repeated `AI connection check failed` codes in API logs; inference-stage failures alone do not identify the upstream cause. Exercise a test alert before admitting users. See [operations](operations.md) for backup, recovery, and worker checks.

| Case | Evidence to record |
| --- | --- |
| Colleague A on OpenAI, colleague B on Azure OpenAI | Successful email sign-in, independent projects, and successful real provider checks. |
| Passing OrangeHRM batch, once per provider | Batch ID, verified base commit, mapped assertions, and the reviewed diff. Confirm no branch or PR exists before clicking **Create draft PR**. |
| Mixed batch (one missing or unmatched assertion) | Entire batch blocked in UI and API; no GitHub writes. |
| Cross-owner access | The other colleague cannot open, modify, or publish the project or batch. |
| Revoked GitHub token | Publish blocked; reconnect and explicitly select **Retry draft PR**. Verify the branch name is unchanged. |
| Base branch moved | Old approval to publish is rejected; verify and review a new batch. An existing draft shows a warning on reopening its review. |
| Lost response after draft creation | Replay/retry returns the same PR link and the repository contains only one PR for that batch branch. Use an approved test transport or a controlled fault injection, not a production outage. |

Record case status, date, batch or request ID, and PR link without credentials. Do not expand access until all live cases pass. Older unpublished batches without current assertion evidence must be verified again; previously published links stay visible.
