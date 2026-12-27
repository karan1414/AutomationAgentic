# Set up AutomationAgentic on a new computer

This guide starts the **local email-login demo** and takes you through one test batch. It runs on your computer, uses a test inbox for sign-in, and doesn’t need a hosted Supabase account or a public deployment. For a private deployment with real email, use the [hosted pilot guide](hosted-pilot-setup.md) instead.

## 1. Install the prerequisites

Use a macOS or Linux terminal, or a WSL 2 terminal on Windows with Docker integration enabled. You need Git, Python 3, Make, OpenSSL, and a running Docker setup with Compose and access to the Docker daemon.

Check that the commands are available:

```sh
git --version
python3 --version
make --version
openssl version
docker compose version
docker info --format '{{.ServerVersion}}'
```

If the last command fails, start Docker and try again. The first build downloads container images and dependencies. You don’t need to install Node.js, PostgreSQL, or Supabase separately for this Compose setup.

## 2. Get the right version of the code

Use a GitHub account with access to the **AutomationAgentic application repository**. This is separate from the test repository you’ll connect in the app.

```sh
git clone https://github.com/karan1414/AutomationAgentic.git
cd AutomationAgentic
git switch <shared-branch>
```

Replace `<shared-branch>` with the branch from the project owner; omit that line if the default branch already contains this version. If the latest changes haven’t been pushed, a clone won’t include them. Use the source bundle or revision supplied by the project owner. Before continuing, check that the checkout includes [the login-demo Compose file](../compose.login-demo.yaml) and [its startup script](../infra/login-demo.sh).

## 3. Prepare local settings

From the repository root, run:

```sh
make init
```

This generates your private local environment file if it doesn’t already exist. Don’t copy someone else’s keys into it or regenerate the keys for an existing database.

- **To test sign-in only:** No external service keys are needed. Skip to step 4.
- **To run a real test batch:** In your local environment file, set `STAGING_HOSTS` to the approved test **hostnames**, without `https://` or a path. For example, if you’re authorized to use the OrangeHRM demo:

  ```dotenv
  STAGING_HOSTS=opensource-demo.orangehrmlive.com
  ```

  Have a fine-grained GitHub token for your approved test repository, a working OpenAI or Azure OpenAI key, and the staging test account details if the site requires login. You’ll enter those in the app, not in the feature file. For Azure OpenAI, also have the resource endpoint and deployment name.

## 4. Start the local app

```sh
make login-demo
```

This builds and starts the app, applies database migrations, and starts the local auth service and inbox. Wait for the command to finish. Then open:

- [AutomationAgentic](http://127.0.0.1:3030)
- [Local test inbox](http://127.0.0.1:8025)

Use **127.0.0.1**, not **localhost**, for the app. The sign-in link and browser cookie use the exact configured address. If you change `WEB_PORT`, use that port in the app URL; the inbox stays on port 8025.

## 5. Sign in

1. On the app’s sign-in screen, enter `demo@example.test` and request a link.
2. Open the latest message in the local test inbox and click its link **in the same browser profile**.
3. The app should open **Projects**. If you only want to confirm setup, you can stop here.
4. To check a second account, repeat with `second@example.test` in a separate browser profile.

The message appears in the local test inbox, not in your real email. Local demo users start with their own projects; they don’t inherit projects or credentials from another computer.

## 6. Connect a test repository and approve its rules

1. Select **New project**.
2. Enter a project name, the approved GitHub **test repository** URL, and its target branch. Leave the branch blank to use the repository default.
3. Enter your fine-grained token scoped to that test repository. The pilot expects **Contents** and **Pull requests** to be set to **Read and write**. Don’t use a token for the AutomationAgentic application repository unless that is deliberately your test target.
4. Select **OpenAI** and enter the model ID your key can use, or select **Azure OpenAI** and enter your resource endpoint and deployment name. Enter the provider’s API key. The local demo does not copy a developer’s AI credentials into a project.
5. Click **Test AI connection**, then **Connect project**.
6. Select **Analyse repository**. Review the proposed rules and click **Approve and continue**. This unlocks **Upload and verify**.

## 7. Verify an OrangeHRM test

1. In **Upload and verify**, choose [orangehrm-login.feature](../contracts/orangehrm-login.feature). Its expected result is that the Dashboard heading appears after sign-in.
2. Enter your authorized staging URL. For the OrangeHRM demo example, use `https://opensource-demo.orangehrmlive.com/web/index.php/auth/login`.
3. Enter the **test account** username and password for that site if required. These are not the AutomationAgentic sign-in details. The feature file should not contain passwords.
4. Click **Verify batch** and watch **Batch history**. On a successful run, it shows **Ready for review** and the file’s test result. Click **Review changes** to inspect the generated code. If it is blocked, read the per-file reason.
5. For a verification-only check, stop here: nothing has been pushed. If you also want to test publishing in the approved repository, select **Create draft PR** and wait for **Open draft PR**. The app does not merge it.

## 8. Troubleshoot, stop, or restart

| Symptom | What to check |
| --- | --- |
| `make login-demo` isn’t found | Confirm you are at the repository root and have the shared revision with the local email-login setup. |
| Docker won’t start the stack | Run `docker compose ps`. Check that Docker is running and that ports 3030, 8025, and 54321 aren’t already in use. |
| “Could not request a link” | Open the app at `http://127.0.0.1:3030`, not `localhost`, and use one of the two demo addresses. |
| No email or the link expired | Use the local inbox, request a fresh link, and open the newest message in the same browser profile. |
| “Staging hostname is not approved” | Add the exact hostname to `STAGING_HOSTS`, then rerun `make login-demo`. |
| GitHub or AI access fails | Check the token’s repository selection and permissions, or retry **Test AI connection** with the correct model or deployment. |

To stop the app **and** the local auth and inbox containers without deleting their data:

```sh
docker compose --env-file .env --env-file .local/login-demo.env \
  -f compose.yaml -f compose.login-demo.yaml down
```

Run `make login-demo` to start again. Don’t add `-v` unless you intend to delete local databases and stored data. For the bigger picture, see [How AutomationAgentic works](how-it-works.md) and the [technical architecture](architecture.md).
