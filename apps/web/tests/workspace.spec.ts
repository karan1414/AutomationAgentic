import { test, expect, type Page } from '@playwright/test';

const repo = {
  id: 'shop',
  github_connected: true,
  github_repo_id: 51,
  installation_id: 9,
  name: 'Shop',
  repository_url: 'https://github.com/example/shop',
  staging_url: 'https://shop.example.org',
  base_branch: 'main',
  mcp_config: { profile: 'managed-playwright', browser: 'chromium' },
  provider: 'playwright',
  language: 'typescript',
  created_at: new Date().toISOString(),
};
const installation = { id: 9, account: 'example', manage_url: 'https://github.com/settings/installations/9' };
const repository = { id: 51, full_name: 'example/shop', default_branch: 'main' };
const capabilities = {
  stacks: [{ provider: repo.provider, language: repo.language, profiles: [repo.mcp_config] }],
};
const run = {
  project_id: repo.id,
  created_at: repo.created_at,
  attempts: 1,
  repairs: 0,
  kind: 'generation',
  stage: 'publish',
  framework_version: 1,
};
const draft = {
  project_id: repo.id,
  source_sha: 'a'.repeat(40),
  proposed_rules: 'Use signIn',
  version: 2,
};

const session = { github_id: 123, login: 'qa-owner', csrf_token: 'csrf-secret' };
const signedOut = { status: 401, json: { code: 'unauthenticated', message: 'Denied' } };

test('hosted review saves edits and keeps approval active while a new proposal is reviewed', async ({ page }) => {
  const findings = {
    framework: 'Playwright Test / TypeScript',
    test_folders: ['specs/auth'],
    reusable_helpers: ['pages/Login.ts: signIn'],
    conflicts: ['specs/auth/legacy.spec.ts uses a skip modifier'],
    scan_coverage: 'source files: 5',
  };
  const proposals = [
    { ...draft, findings, version: 1 },
    { ...draft, findings: { ...findings, conflicts: [] }, proposed_rules: 'Reuse signIn and signOut' },
  ];
  let latest = 1;
  const approvals = new Map<number, string>();
  let active: number | undefined;
  await page.route('**/api/v1/**', (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.endsWith('/session')) return route.fulfill({
      json: { email_signin: true, login: 'colleague@example.org', csrf_token: 'csrf' },
    });
    if (path.endsWith('/capabilities')) return route.fulfill({ json: capabilities });
    const project = { ...repo, github_access: 'token', latest_version: latest, active_version: active };
    if (path.endsWith('/projects')) return route.fulfill({ json: { items: [project] } });
    if (path.endsWith('/shop')) return route.fulfill({ json: project });
    if (path.endsWith('/jobs')) {
      if (request.method() === 'POST') {
        expect(request.postDataJSON()).toEqual({ kind: 'analysis' });
        latest = 2;
      }
      const jobs = proposals.slice(0, latest).map(({ version }) => ({
        ...run, kind: 'analysis', stage: 'analyse', status: 'succeeded',
        id: 'analysis-' + version, framework_version: version,
      }));
      return request.method() === 'POST'
        ? route.fulfill({ status: 202, json: jobs.at(-1) })
        : route.fulfill({ json: { items: jobs } });
    }
    const version = Number(path.match(/\/frameworks\/(\d+)/)?.[1]);
    if (version) {
      if (path.endsWith('/approval')) {
        active = version;
        approvals.set(version, request.postDataJSON().rules);
      }
      return route.fulfill({ json: {
        ...proposals[version - 1], approved: approvals.has(version), approved_rules: approvals.get(version),
      } });
    }
    return route.abort();
  });
  await page.goto('/');
  await page.getByRole('button', { name: /Shop/ }).click();
  await expect(page.getByText(findings.reusable_helpers[0])).toBeVisible();
  await expect(page.getByText(findings.conflicts[0])).toBeVisible();
  await expect(page.getByText(findings.test_folders[0], { exact: true })).toBeVisible();
  await page.getByLabel('Framework rules').fill('Use the shared sign-in helper.');
  await page.getByRole('button', { name: 'Approve and continue' }).click();
  await expect(page.getByRole('heading', { name: 'Active rules v1' })).toBeVisible();
  await page.reload();
  await expect(page.getByText('Use the shared sign-in helper.')).toBeVisible();
  await page.getByRole('button', { name: 'Reanalyse repository' }).click();
  await expect(page.getByRole('heading', { name: 'Review proposed rules v2' })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Active rules v1' })).toBeVisible();
  await expect(page.getByRole('button', { name: /Generate test|Create draft PR/ })).toHaveCount(0);
  await page.getByRole('button', { name: 'Approve and continue' }).click();
  await expect(page.getByRole('heading', { name: 'Active rules v2' })).toBeVisible();
  await page.getByText('View rules v1', { exact: true }).click();
  await expect(page.getByText('Use the shared sign-in helper.')).toBeVisible();
});

async function login(page: Page) {
  await page.route('**/api/v1/auth/session', (route) => route.fulfill({ json: session }));
  await page.goto('/');
}

test('sign-in uses a GitHub redirect, shows cancellation and never asks for a token', async ({ page }) => {
  await page.route('**/api/v1/auth/session', (route) => route.fulfill(signedOut));
  await page.route('**/api/v1/auth/github/start', (route) =>
    route.fulfill({ status: 302, headers: { Location: '/?auth_error=denied' } }),
  );
  await page.goto('/');
  await expect(page.getByLabel('Application token')).toHaveCount(0);
  await page.getByRole('link', { name: 'Continue with GitHub' }).click();
  await expect(page.locator('main [role=alert]')).toContainText('cancelled');
  await expect(page).toHaveURL('/');
});

test('session survives reload and logout revokes it through a CSRF-protected POST', async ({ page }) => {
  let authenticated = true;
  let signOutAttempts = 0;
  await page.route('**/api/v1/**', (route) => {
    const request = route.request();
    expect(request.headers().authorization).toBeUndefined();
    const path = new URL(request.url()).pathname;
    if (path.endsWith('/session'))
      return route.fulfill(authenticated ? { json: session } : signedOut);
    if (path.endsWith('/logout')) {
      expect(request.method()).toBe('POST');
      expect(request.headers()['x-csrf-token']).toBe(session.csrf_token);
      signOutAttempts++;
      authenticated = false;
      return route.fulfill({ status: 204 });
    }
    if (path.endsWith('/capabilities')) return route.fulfill({ json: capabilities });
    return route.fulfill({ json: { items: [repo] } });
  });
  await page.goto('/');
  await expect(page.getByText('@qa-owner')).toBeVisible();
  await page.reload();
  await expect(page.getByRole('button', { name: /Shop/ })).toBeVisible();
  await page.getByRole('button', { name: 'Sign out' }).click();
  await expect(page.getByRole('link', { name: 'Continue with GitHub' })).toBeVisible();
  await page.reload();
  await expect(page.getByRole('link', { name: 'Continue with GitHub' })).toBeVisible();
  expect(signOutAttempts).toBe(1);
});

test('expired workspace session clears project data and prompts for sign-in', async ({ page }) => {
  await page.route('**/api/v1/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/capabilities')) return route.fulfill({ json: capabilities });
    if (path.endsWith('/projects')) return route.fulfill({ json: { items: [repo] } });
    return route.fulfill(signedOut);
  });
  await login(page);
  await page.getByRole('button', { name: /Shop/ }).click();
  await expect(page.locator('main [role=alert]')).toContainText('session expired');
  await expect(page.getByRole('link', { name: 'Continue with GitHub' })).toBeVisible();
  await expect(page.getByText('Shop')).toHaveCount(0);
});

test('create project, handle lost response, poll analysis, edit proposal and load a feature', async ({
  page,
}) => {
  const keys: string[] = [];
  const posted: unknown[] = [];
  let complete = false;
  let approved = '';
  let polls = 0;
  const analysis = { ...run, id: 'a1', kind: 'analysis', stage: 'analyse', status: 'running' };
  const blocked = {
    ...run,
    id: 'g1',
    stage: 'inspect',
    status: 'blocked',
    summary: 'Provide test account',
    error_code: 'needs_input',
  };
  await page.route('**/api/v1/**', async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname.slice(7);
    if (path === '/capabilities') return route.fulfill({ json: capabilities });
    if (path === '/github/installations') return route.fulfill({ json: { items: [installation] } });
    if (path === '/github/installations/9/repositories') {
      return route.fulfill({ json: new URL(req.url()).searchParams.get('page') === '2'
        ? { items: [repository] }
        : { items: [{ ...repository, id: 50, full_name: 'example/blog' }], next_page: 2 } });
    }
    if (path === '/github/installations/9/repositories/51/branches')
      return route.fulfill({ json: { items: [{ name: 'dev' }, { name: 'main' }] } });
    if (path === '/projects' && req.method() === 'GET') return route.fulfill({ json: { items: [] } });
    if (path === '/projects') {
      keys.push(req.headers()['idempotency-key']);
      if (keys.length === 1) return route.abort();
      expect(req.postDataJSON()).toMatchObject({
        installation_id: 9, github_repo_id: 51, base_branch: 'main',
        credentials: { username: 'qa', password: 'demo-staging-secret' },
      });
      expect(req.postDataJSON()).not.toHaveProperty('repository_url');
      expect(req.postDataJSON().credentials).not.toHaveProperty('github_token');
      return route.fulfill({ status: 201, json: repo });
    }
    if (path === '/projects/shop')
      return route.fulfill({
        json: {
          ...repo,
          latest_version: complete ? 1 : undefined,
          active_version: approved ? 1 : undefined,
        },
      });
    if (path === '/projects/shop/jobs' && req.method() === 'POST') {
      posted.push(req.postDataJSON());
      return route.fulfill({ status: 202, json: posted.length === 1 ? analysis : blocked });
    }
    if (path === '/projects/shop/jobs/a1') {
      complete = true;
      polls++;
      return route.fulfill({ json: { ...analysis, status: 'succeeded' } });
    }
    if (path === '/projects/shop/jobs')
      return route.fulfill({
        json: {
          items: [
            ...(posted.length > 1 ? [blocked] : []),
            { ...analysis, status: complete ? 'succeeded' : 'running' },
          ],
        },
      });
    if (path.endsWith('/approval')) approved = req.postDataJSON().rules;
    return route.fulfill({
      json: { ...draft, version: 1, approved: !!approved, approved_rules: approved || undefined },
    });
  });
  await login(page);
  await page.getByRole('button', { name: 'New project' }).click();
  await expect(page.getByLabel('GitHub account')).toHaveValue('9');
  await expect(page.getByRole('link', { name: 'Manage access' })).toHaveAttribute('href', installation.manage_url);
  await page.getByRole('button', { name: 'Load more: Repository' }).click();
  await page.getByRole('combobox', { name: 'Repository', exact: true }).selectOption('51');
  await expect(page.getByLabel('Base branch')).toHaveValue('main');
  await page.getByLabel('Project name').fill(repo.name);
  await page.getByLabel('Staging URL').fill(repo.staging_url);
  await expect(page.getByLabel('GitHub token')).toHaveCount(0);
  await page.getByText('Test account and MCP token (optional)').click();
  await page.getByLabel('Test username').fill('qa');
  await page.getByLabel('Test password').fill('demo-staging-secret');
  await page.getByRole('button', { name: 'Connect and analyse' }).dblclick();
  await expect(page.getByLabel('Framework rules')).toHaveValue('Use signIn');
  expect(keys).toHaveLength(2);
  expect(keys[0]).toBeTruthy();
  expect(keys[1]).toBe(keys[0]);
  expect(posted).toEqual([{ kind: 'analysis' }]);
  await page.getByLabel('Framework rules').fill('Use existing LoginPage.signIn');
  await page.getByRole('button', { name: 'Approve rules' }).click();
  await expect(page.getByText('Use existing LoginPage.signIn')).toBeVisible();
  const content = 'Feature: Login\n Scenario: Valid\n Then I see Dashboard';
  await page
    .locator('input[type=file]')
    .setInputFiles({ name: 'login.feature', mimeType: 'text/plain', buffer: Buffer.from(content) });
  await expect(page.getByLabel('Scenario')).toHaveValue(content);
  await page.getByRole('button', { name: 'Generate test' }).click();
  await expect(page.getByText('Provide test account')).toBeVisible();
  expect(posted.at(-1)).toEqual({ kind: 'generation', input_type: 'feature', input_text: content });
  expect(polls).toBe(1);
  const stored = await page.evaluate(() =>
    JSON.stringify([localStorage, sessionStorage, document.cookie, document.body.innerHTML]),
  );
  expect(stored).not.toContain('demo-staging-secret');
  expect(stored).not.toContain(session.csrf_token);
});

test('new proposal coexists with active rules; stale approval reloads; both test results link to drafts', async ({
  page,
}) => {
  let latest = 2;
  const project = () => ({ ...repo, latest_version: latest, active_version: 1 });
  await page.route('**/api/v1/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/capabilities')) return route.fulfill({ json: capabilities });
    if (path.endsWith('/projects')) return route.fulfill({ json: { items: [project()] } });
    if (path.endsWith('/shop')) return route.fulfill({ json: project() });
    if (path.endsWith('/jobs'))
      return route.fulfill({
        json: {
          items: [
            {
              ...run,
              id: 'g1',
              status: 'draft_pr',
              test_result: 'failed',
              pr_url: repo.repository_url + '/pull/7',
            },
            {
              ...run,
              id: 'g2',
              status: 'succeeded',
              test_result: 'passed',
              pr_url: repo.repository_url + '/pull/8',
            },
          ],
        },
      });
    if (path.endsWith('/approval')) {
      latest++;
      return route.fulfill({ status: 409, json: { code: 'stale_version', message: 'Stale' } });
    }
    return route.fulfill({
      json: path.endsWith('/1')
        ? { ...draft, version: 1, approved: true, approved_rules: 'Existing rules' }
        : { ...draft, version: latest },
    });
  });
  await login(page);
  await page.getByRole('button', { name: /Shop/ }).click();
  await expect(page.getByText('Active rules v1')).toBeVisible();
  await expect(page.getByText('Review proposed rules v2')).toBeVisible();
  await page.getByRole('button', { name: 'Approve rules' }).click();
  await expect(page.locator('main [role=alert]')).toContainText('framework changed');
  await expect(page.getByText('Review proposed rules v3')).toBeVisible();
  for (const [result, number] of [['failed', 7], ['passed', 8]] as const) {
    const job = page.getByRole('article').filter({ hasText: 'Tests ' + result });
    await expect(job.getByRole('link', { name: 'Review draft PR' })).toHaveAttribute(
      'href',
      repo.repository_url + '/pull/' + number,
    );
  }
});

test('mobile credential rotation clears secrets after errors and replaces the entire set', async ({
  page,
}) => {
  await page.setViewportSize({ width: 375, height: 700 });
  const attempts: unknown[] = [];
  await page.route('**/api/v1/**', (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.endsWith('/capabilities')) return route.fulfill({ json: capabilities });
    if (path.endsWith('/projects')) return route.fulfill({ json: { items: [repo] } });
    if (path.endsWith('/shop')) return route.fulfill({ json: repo });
    if (path.endsWith('/jobs')) return route.fulfill({ json: { items: [] } });
    attempts.push(request.postDataJSON());
    return attempts.length === 1
      ? route.fulfill({ status: 403, json: { code: 'access_denied', message: 'GitHub denied access.' } })
      : route.fulfill({ status: 204 });
  });
  await login(page);
  await page.getByRole('button', { name: /Shop/ }).click();
  await page.getByRole('button', { name: 'Credentials' }).click();
  await expect(page.getByLabel('GitHub token')).toHaveCount(0);
  await page.getByText('Test account and MCP token (optional)').click();
  await page.getByLabel('Test username').fill('qa');
  await page.getByLabel('Test password').fill('denied');
  await page.getByRole('button', { name: 'Replace credentials' }).click();
  await expect(page.getByText('GitHub denied access.')).toBeVisible();
  await expect(page.getByLabel('Test password')).toHaveValue('');
  await expect(page.getByLabel('Test username')).toHaveValue('');
  await page.getByRole('button', { name: 'Replace credentials' }).click();
  await expect(page.getByText('Credentials replaced.')).toBeVisible();
  expect(attempts).toEqual([{ username: 'qa', password: 'denied' }, {}]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
});

test('install returns to project creation with pending organization approval', async ({ page }) => {
  await page.route('**/api/v1/**', (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.endsWith('/capabilities')) return route.fulfill({ json: capabilities });
    if (path.endsWith('/install')) {
      expect(request.method()).toBe('POST');
      expect(request.headers()['x-csrf-token']).toBe(session.csrf_token);
      return route.fulfill({ json: { url: 'https://github.com/apps/example/installations/new' } });
    }
    return route.fulfill({ json: { items: [] } });
  });
  await page.route('https://github.com/apps/example/installations/new', (route) =>
    route.fulfill({ status: 302, headers: { Location: 'http://127.0.0.1:3977/?installation=pending' } }),
  );
  await login(page);
  await page.getByRole('button', { name: 'New project' }).click();
  await expect(page.getByText(/Install the app on the account/)).toBeVisible();
  await page.getByRole('button', { name: 'Install GitHub App' }).click();
  await expect(page.getByText(/Installation pending/)).toBeVisible();
  await expect(page.getByRole('heading', { name: 'New project' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Connect and analyse' })).toHaveCount(0);
  await expect(page).toHaveURL('/');
});

test('disconnected project needs a verified installation, never a personal token', async ({ page }) => {
  let connected = false;
  let denied = true;
  const project = () => ({ ...repo, github_connected: connected, installation_id: connected ? 9 : undefined });
  await page.route('**/api/v1/**', (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.endsWith('/capabilities')) return route.fulfill({ json: capabilities });
    if (path.endsWith('/projects')) return route.fulfill({ json: { items: [project()] } });
    if (path.endsWith('/shop')) return route.fulfill({ json: project() });
    if (path.endsWith('/jobs')) return route.fulfill({ json: { items: [] } });
    if (path.endsWith('/installations')) {
      return denied
        ? route.fulfill({ status: 403, json: { code: 'access_denied', message: 'Authorization revoked.' } })
        : route.fulfill({ json: { items: [installation] } });
    }
    expect(path).toBe('/api/v1/projects/shop/installation');
    expect(request.method()).toBe('PUT');
    expect(request.postDataJSON()).toEqual({ installation_id: 9 });
    expect(request.headers()['x-csrf-token']).toBe(session.csrf_token);
    connected = true;
    return route.fulfill({ json: project() });
  });
  await login(page);
  await page.getByRole('button', { name: /Shop/ }).click();
  await expect(page.getByRole('button', { name: 'Analyse repository' })).toBeDisabled();
  await expect(page.getByRole('link', { name: 'reauthorize GitHub' })).toHaveAttribute(
    'href', '/api/v1/auth/github/start',
  );
  denied = false;
  await page.getByRole('button', { name: 'Refresh access' }).click();
  await page.getByRole('button', { name: 'Reconnect repository' }).click();
  await expect(page.getByRole('button', { name: 'Analyse repository' })).toBeEnabled();
  await expect(page.getByRole('button', { name: 'Reconnect repository' })).toHaveCount(0);
});

test('local demo opens Projects directly and shows test results without a PR', async ({ page }) => {
  await page.route('**/api/v1/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/github-token'))
      return route.fulfill({ json: { status: 'not_connected' } });
    if (path.endsWith('/session'))
      return route.fulfill({ json: { demo: true, login: 'Local demo', csrf_token: 'demo-csrf' } });
    if (path.endsWith('/capabilities')) return route.fulfill({ json: capabilities });
    if (path.endsWith('/projects')) return route.fulfill({ json: { items: [repo] } });
    if (path.endsWith('/shop')) return route.fulfill({ json: repo });
    if (path.endsWith('/jobs'))
      return route.fulfill({ json: { items: [{
        ...run, id: 'demo', status: 'blocked', error_code: 'needs_input', test_result: 'passed',
        summary: '1 Playwright test passed. Local demo: GitHub publishing is off.',
      }] } });
    return route.abort();
  });
  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Projects' })).toBeVisible();
  await page.reload();
  await expect(page.getByText('Local workspace · No login')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Sign out' })).toHaveCount(0);
  await page.getByRole('button', { name: /Shop/ }).click();
  await expect(page.getByText('Local result')).toBeVisible();
  await expect(page.getByText(/Tests passed/)).toBeVisible();
  await expect(page.getByRole('link', { name: 'Review draft PR' })).toHaveCount(0);
});

test('local token is saved once, cleared on success and failure, and survives reload', async ({ page }) => {
  let connected = false;
  let saves = 0;
  await page.route('**/api/v1/**', route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.endsWith('/session'))
      return route.fulfill({ json: { demo: true, login: 'Local demo', csrf_token: 'csrf' } });
    if (path.endsWith('/capabilities')) return route.fulfill({ json: capabilities });
    if (path.endsWith('/projects')) return route.fulfill({ json: { items: [repo] } });
    if (path.endsWith('/shop')) return route.fulfill({ json: repo });
    if (path.endsWith('/jobs')) return route.fulfill({ json: { items: [] } });
    if (path.endsWith('/github-token')) {
      if (request.method() === 'GET')
        return route.fulfill({ json: { status: connected ? 'connected' : 'not_connected' } });
      expect(request.headers()['x-csrf-token']).toBe('csrf');
      saves++;
      if (saves === 2)
        return route.fulfill({ status: 403, json: { code: 'access_denied', message: 'Token rejected' } });
      expect(request.postDataJSON()).toEqual({ github_token: 'private-ui-marker' });
      connected = true;
      return route.fulfill({ status: 204 });
    }
    return route.abort();
  });
  await page.goto('/');
  await page.getByRole('button', { name: /Shop/ }).click();
  await expect(page.getByText('Not connected', { exact: true })).toBeVisible();
  await page.getByLabel('GitHub token', { exact: true }).fill('private-ui-marker');
  await page.getByRole('button', { name: 'Save GitHub access' }).click();
  await expect(page.getByText('Connected', { exact: true })).toBeVisible();
  await expect(page.getByLabel('GitHub token', { exact: true })).toHaveValue('');
  await page.reload();
  await page.getByRole('button', { name: /Shop/ }).click();
  await expect(page.getByText('Connected', { exact: true })).toBeVisible();
  await page.getByLabel('GitHub token', { exact: true }).fill('invalid-marker');
  await page.getByRole('button', { name: 'Save GitHub access' }).click();
  await expect(page.getByText('Token rejected')).toBeVisible();
  await expect(page.getByLabel('GitHub token', { exact: true })).toHaveValue('');
  expect(await page.evaluate(() => JSON.stringify([localStorage, sessionStorage, document.body.innerHTML])))
    .not.toMatch(/private-ui-marker|invalid-marker/);
  expect(saves).toBe(2);
});

test('validation rejection shows source location and correction as plain text', async ({ page }) => {
  const summary = [
    'Skipping or suppressing checks is not allowed.',
    'File: tests/login.spec.ts',
    'Line: 12',
    "Code: test.skip('Missing credentials');",
    'Correction: Throw a clear error if credentials are missing; never skip.',
  ].join('\n');
  await page.route('**/api/v1/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/session')) return route.fulfill({ json: session });
    if (path.endsWith('/capabilities')) return route.fulfill({ json: capabilities });
    if (path.endsWith('/projects')) return route.fulfill({ json: { items: [repo] } });
    if (path.endsWith('/shop')) return route.fulfill({ json: repo });
    if (path.endsWith('/jobs')) return route.fulfill({ json: { items: [{
      ...run, id: 'rejected', stage: 'verify', status: 'blocked', error_code: 'unsafe_change', summary,
    }] } });
    return route.abort();
  });
  await page.goto('/');
  await page.getByRole('button', { name: /Shop/ }).click();
  const explanation = page.locator('article p').filter({ hasText: 'Skipping or suppressing' });
  await expect(explanation).toHaveText(summary);
  await expect(explanation).toHaveCSS('white-space', 'pre-wrap');
  await expect(page.getByRole('link', { name: 'Review draft PR' })).toHaveCount(0);
});

test('hosted pilot signs in by email and connects a repository with Azure settings', async ({ page }) => {
  let signedIn = false;
  await page.route('**/api/v1/**', route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.endsWith('/auth/mode')) return route.fulfill({ json: { mode: 'email' } });
    if (path.endsWith('/auth/session')) return route.fulfill(signedIn
      ? { json: { email_signin: true, login: 'colleague@example.org', csrf_token: 'csrf' } }
      : signedOut);
    if (path.endsWith('/auth/email/start')) {
      expect(request.postDataJSON()).toEqual({ email: 'colleague@example.org' });
      signedIn = true;
      return route.fulfill({ status: 204 });
    }
    if (path.endsWith('/capabilities')) return route.fulfill({ json: capabilities });
    if (path.endsWith('/projects')) return route.fulfill({ json: { items: [] } });
    if (path.endsWith('/ai/test')) {
      expect(request.headers()['x-csrf-token']).toBe('csrf');
      expect(request.postDataJSON().provider).toBe('azure_openai');
      expect(request.postDataJSON()).not.toHaveProperty('github_token');
      return route.fulfill({ status: 204 });
    }
    if (path.endsWith('/projects/hosted')) {
      expect(request.postDataJSON()).toEqual({
        name: 'Shop', repository_url: repo.repository_url, github_token: 'github_pat_fixture',
        base_branch: 'main', ai: {
          provider: 'azure_openai', model: 'team-model', endpoint: 'https://fixture.openai.azure.com',
          api_key: 'temporary-provider-key',
        },
      });
      return route.fulfill({ status: 201, json: { ...repo, github_access: 'token' } });
    }
    if (path.endsWith('/shop')) return route.fulfill({ json: { ...repo, github_access: 'token' } });
    if (path.endsWith('/jobs')) return route.fulfill({ json: { items: [] } });
    return route.abort();
  });
  await page.goto('/');
  await page.getByLabel('Email address').fill('colleague@example.org');
  await page.getByRole('button', { name: 'Send sign-in link' }).click();
  await expect(page.getByText(/check your inbox/)).toBeVisible();
  // The backend callback is tested separately; simulate the return with a cookie session.
  await page.reload();
  await page.getByRole('button', { name: 'New project' }).click();
  await expect(page.getByRole('button', { name: 'Install GitHub App' })).toHaveCount(0);
  await page.getByLabel('AI provider').selectOption('azure_openai');
  await page.getByLabel('Azure resource endpoint').fill('https://fixture.openai.azure.com');
  await page.getByLabel('Deployment name').fill('team-model');
  await page.getByLabel('AI API key').fill('temporary-provider-key');
  await page.getByRole('button', { name: 'Test AI connection' }).click();
  await expect(page.getByText('AI connection verified.')).toBeVisible();
  await page.getByLabel('Project name').fill('Shop');
  await page.getByLabel('GitHub repository URL').fill(repo.repository_url);
  await page.getByLabel('Base branch').fill('main');
  await page.getByLabel('GitHub token').fill('github_pat_fixture');
  await page.getByRole('button', { name: 'Connect project' }).click();
  await expect(page.getByRole('heading', { name: 'Shop' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Analyse repository' })).toBeEnabled();
  expect(await page.evaluate(() => JSON.stringify([localStorage, sessionStorage, document.body.innerHTML])))
    .not.toMatch(/github_pat_fixture|temporary-provider-key/);
});

test('hosted batch verifies all selected files and restores blocked results after reload', async ({ page }) => {
  const project = { ...repo, github_access: 'token', latest_version: 1, active_version: 1 };
  const waiting = {
    id: 'batch1', project_id: project.id, framework_version: 1, status: 'queued', stage: 'pending',
    created_at: repo.created_at,
    results: [{ name: 'login.feature', status: 'pending' }, { name: 'logout.txt', status: 'pending' }],
  };
  const blocked = {
    ...waiting, status: 'blocked', stage: 'verify',
    summary: 'At least one file could not be verified. The entire batch is blocked.',
    results: [
      { name: 'login.feature', status: 'passed', mapping: { Dashboard: 'Signs in' } },
      { name: 'logout.txt', status: 'blocked', summary: 'State the expected result explicitly.' },
    ],
  };
  let submitted = false;
  let completed = false;
  await page.route('**/api/v1/**', (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.endsWith('/session')) return route.fulfill({
      json: { email_signin: true, login: 'colleague@example.org', csrf_token: 'csrf' },
    });
    if (path.endsWith('/capabilities')) return route.fulfill({ json: capabilities });
    if (path.endsWith('/projects')) return route.fulfill({ json: { items: [project] } });
    if (path.endsWith('/shop')) return route.fulfill({ json: project });
    if (path.endsWith('/jobs')) return route.fulfill({ json: { items: [] } });
    if (path.endsWith('/frameworks/1')) return route.fulfill({
      json: { ...draft, version: 1, approved: true, approved_rules: 'Use the shared page object.' },
    });
    if (path.endsWith('/batches')) {
      if (request.method() === 'POST') {
        expect(request.headers()['x-csrf-token']).toBe('csrf');
        expect(request.headers()['idempotency-key']).toBeTruthy();
        expect(request.postDataJSON()).toEqual({
          framework_version: 1, staging_url: 'https://staging.example.org/',
          credentials: { username: 'test-user', password: 'private-staging-value' },
          files: [
            { name: 'login.feature', text: 'Feature: Login' },
            { name: 'logout.txt', text: 'Click logout.' },
          ],
        });
        submitted = true;
        return route.fulfill({ status: 202, json: waiting });
      }
      return route.fulfill({ json: { items: submitted ? [completed ? blocked : waiting] : [] } });
    }
    if (path.endsWith('/batches/batch1')) {
      completed = true;
      return route.fulfill({ json: blocked });
    }
    return route.abort();
  });
  await page.goto('/?project=shop');
  const input = page.getByLabel('Test files');
  const loginFile = { name: 'login.feature', mimeType: 'text/plain', buffer: Buffer.from('Feature: Login') };
  await input.setInputFiles(loginFile);
  await expect(page.getByRole('button', { name: 'Verify batch' })).toBeEnabled();
  await input.setInputFiles([loginFile, { ...loginFile, name: 'LOGIN.FEATURE' }]);
  await expect(page.locator('main [role=alert]')).toContainText('uniquely named');
  await expect(page.getByRole('button', { name: 'Verify batch' })).toBeDisabled();
  await input.setInputFiles([loginFile, {
    name: 'logout.txt', mimeType: 'text/plain', buffer: Buffer.from('Click logout.'),
  }]);
  await page.getByLabel('Approved staging URL').fill('https://staging.example.org/');
  await page.getByLabel('Test username').fill('test-user');
  await page.getByLabel('Test password').fill('private-staging-value');
  await page.getByRole('button', { name: 'Verify batch' }).click();
  await expect(page.getByLabel('Test password')).toHaveValue('');
  await expect(page.getByText(blocked.summary)).toBeVisible();
  await expect(page.getByText('State the expected result explicitly.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Create draft PR' })).toHaveCount(0);
  await page.reload();
  await expect(page.getByText(blocked.summary)).toBeVisible();
  await expect(page.getByLabel('Test password')).toHaveValue('');
});

for (const mode of ['new', 'stale', 'retry']) {
  test('review publication: ' + mode, async ({ page }) => {
    const stale = mode === 'stale';
    const retry = mode === 'retry';
    const failed = '00000000-0000-0000-0000-000000000001';
    const base = 'a'.repeat(40);
    const newBase = 'b'.repeat(40);
    const digest = 'd'.repeat(64);
    const pr = 'https://github.com/example/shop/pull/7';
    const project = { ...repo, github_access: 'token', latest_version: 1, active_version: 1 };
    const results = [{ name: 'login.feature', status: 'passed', mapping: { Dashboard: 'Signs in' } }];
    const batch = {
      id: 'reviewed', project_id: project.id, framework_version: 1, status: 'ready_for_review',
      stage: 'verify', created_at: repo.created_at, results, base_sha: base, digest,
      ...(retry ? { publication: { id: failed, status: 'failed', summary: 'Reconnect GitHub.' } } : {}),
    };
    let requests = 0;
    await page.route('**/api/v1/**', (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (path.endsWith('/session')) return route.fulfill({
        json: { email_signin: true, login: 'colleague@example.org', csrf_token: 'csrf' },
      });
      if (path.endsWith('/capabilities')) return route.fulfill({ json: capabilities });
      if (path.endsWith('/projects')) return route.fulfill({ json: { items: [project] } });
      if (path.endsWith('/shop')) return route.fulfill({ json: project });
      if (path.endsWith('/jobs')) return route.fulfill({ json: { items: [] } });
      if (path.endsWith('/frameworks/1')) return route.fulfill({
        json: { ...draft, version: 1, approved: true, approved_rules: 'Use the shared helper.' },
      });
      const published = { ...batch, publication: { status: 'published', pr_url: pr } };
      if (path.endsWith('/batches')) return route.fulfill({ json: { items: [requests ? published : batch] } });
      if (path.endsWith('/batches/reviewed')) return route.fulfill({ json: published });
      if (path.endsWith('/base-status')) return route.fulfill({ json: {
        base_sha: base, current_base_sha: newBase,
      } });
      if (path.endsWith('/review')) return route.fulfill({ json: {
        ...batch, current_base_sha: stale ? newBase : base, summary: '2 Playwright tests passed.',
        test_result: 'passed', tests: ['tests/login.spec.ts'], reused: ['LoginPage'], files: [
          {
            path: 'tests/login.spec.ts', added: false, before: 'old test\n', after: 'reviewed test\n',
            edits: [{ kind: 'replace', before_start: 0, before_end: 1, after_start: 0, after_end: 1 }],
          },
          {
            path: 'tests/auth/extra.spec.ts', added: true, before: '', after: 'new test\n',
            edits: [{ kind: 'insert', before_start: 0, before_end: 0, after_start: 0, after_end: 1 }],
          },
        ],
      } });
      if (path.endsWith('/publish')) {
        requests++;
        expect(request.method()).toBe('POST');
        expect(request.headers()['x-csrf-token']).toBe('csrf');
        expect(request.headers()['idempotency-key']).toBeTruthy();
        expect(request.postDataJSON()).toEqual({ digest, ...(retry ? { retry_of: failed } : {}) });
        return route.fulfill({ status: 202, json: { ...batch, publication: { status: 'queued' } } });
      }
      return route.abort();
    });
    await page.goto('/?project=shop');
    await page.getByRole('button', { name: 'Review changes' }).click();
    const review = page.getByRole('dialog', { name: 'Review changes' });
    await expect(review.getByRole('table').getByText('old test')).toBeVisible();
    await expect(review.getByRole('table').getByText('reviewed test')).toBeVisible();
    await expect(review.getByRole('table').getByRole('cell', { name: '1', exact: true })).toHaveCount(2);
    await review.getByRole('button', { name: /extra.spec.ts/ }).click();
    await expect(review.getByRole('table').getByText('new test')).toBeVisible();
    expect(requests).toBe(0);
    const create = review.getByRole('button', { name: retry ? 'Retry draft PR' : 'Create draft PR' });
    if (stale) {
      await expect(create).toBeDisabled();
      await expect(review.getByRole('alert')).toContainText('Upload and verify a new batch');
    } else {
      await create.click();
      await expect(review.getByRole('link', { name: 'Open draft PR' })).toHaveAttribute('href', pr);
      await expect(review.getByRole('alert')).toContainText('before marking this draft ready');
      expect(requests).toBe(1);
      await page.reload();
      await expect(page.getByRole('link', { name: 'Open draft PR' })).toHaveAttribute('href', pr);
      expect(requests).toBe(1);
    }
  });
}
