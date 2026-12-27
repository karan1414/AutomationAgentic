# How AutomationAgentic works

AutomationAgentic turns a written test case into a Playwright test for your website. It uses AI to draft the test, runs it in a separate browser against your test site, and lets you review the code before sending it to GitHub.

This guide describes the **email sign-in workspace** used by the hosted pilot and the local login demo.

## From a test idea to a draft pull request

1. **Connect your test repository.** Sign in with an email link. Choose the GitHub repository and branch where the tests belong, then connect OpenAI or Azure OpenAI. The GitHub connection and the AI connection are separate.
2. **Agree on how tests should be written.** Select **Analyse repository**. The app looks at the existing tests and helpers and suggests rules, such as where to put new tests or which login helper to reuse. Edit the rules and approve them. Analysing again won’t silently replace an approval.
3. **Tell the app what to test.** Under **Upload and verify**, upload one or more files describing the steps and the expected result. Enter the approved staging URL and any test login details in the form, not in the files. A staging site is a test copy of your website, not the live service customers use.
4. **Let the app verify the generated code.** The app checks the staging site, drafts Playwright code, and runs the tests in a separate browser. A test with the right title isn’t enough: the app checks that it looked for the right result and that the check actually ran. When you upload several files together, the app also tests their changes together.
5. **Review before publishing.** In **Batch history**, open **Review changes** to see which lines would be added or changed. If you want to send those exact changes to GitHub, select **Create draft PR**. A draft pull request is a proposal for your team to review. The app doesn’t merge it.

## Example: sign in to OrangeHRM

Describe the steps as: “Open the OrangeHRM login page, sign in with the configured test account, then check that the **Dashboard** heading is visible.” If your repository already has a suitable login helper, AutomationAgentic can reuse it rather than writing the login steps again. The generated test reads the test account details at run time instead of hard-coding them.

For this example, a test that only clicks **Login** is not enough. It must also check for the visible **Dashboard** heading.

## What the result means

| Result | What it means |
| --- | --- |
| **Ready for review** | The app saved the verified changes. Check the test results before publishing; this label is not always a pass. |
| **Reproducible assertion failure** | The test ran, but what it checked did not match the expected result on repeated runs. This can still be eligible for draft review, but it is not reported as passed. |
| **Blocked** | The app could not verify a file or the combined changes. If any file is unverified, the whole batch is blocked and can’t be published. |
| **Draft PR created** | Someone explicitly chose to publish. Use **Open draft PR** to see the proposal on GitHub. |

**Nothing is pushed while a batch is being verified.** If the target branch changes before publication, verify a new batch against the updated branch before creating a draft. Keep human review and your normal CI checks in the process.

To try the workflow, start with the [pilot setup guide](hosted-pilot-setup.md). For the services and data behind these steps, see the [technical architecture](architecture.md).
