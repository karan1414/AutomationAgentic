import { test, expect, type Page } from '@playwright/test';

const repo = {
  id: 'shop',
  name: 'Shop',
  repository_url: 'https://github.com/example/shop',
  staging_url: 'https://shop.example.org',
  base_branch: 'main',
  mcp_config: { profile: 'managed-playwright', browser: 'chromium' },
  provider: 'playwright',
  language: 'typescript',
  created_at: new Date().toISOString(),
};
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

async function login(page: Page) {
  await page.goto('/');
  await page.getByLabel('Application token').fill('app-token');
  await page.getByRole('button', { name: 'Sign in' }).click();
}

test('invalid JWT stays on sign-in and clears secret', async ({ page }) => {
  await page.route('**/api/v1/**', (route) =>
    route.fulfill({ status: 401, json: { code: 'unauthenticated', message: 'Denied' } }),
  );
  await login(page);
  await expect(page.locator('main [role=alert]')).toContainText('Invalid or expired');
  await expect(page.getByLabel('Application token')).toHaveValue('');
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
    if (path === '/projects' && req.method() === 'GET') return route.fulfill({ json: { items: [] } });
    if (path === '/projects') {
      keys.push(req.headers()['idempotency-key']);
      if (keys.length === 1) return route.abort();
      expect(req.postDataJSON().credentials.github_token).toBe('demo-github-secret');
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
  await page.getByLabel('Project name').fill(repo.name);
  await page.getByLabel('GitHub repository URL').fill(repo.repository_url);
  await page.getByLabel('Staging URL').fill(repo.staging_url);
  await page.getByLabel('GitHub token').fill('demo-github-secret');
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
  expect(stored).not.toContain('demo-github-secret');
  expect(stored).not.toContain('app-token');
});

test('new proposal coexists with active rules; stale approval reloads; both PR states show links', async ({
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
  await expect(page.getByRole('link', { name: 'Review draft PR' })).toHaveAttribute(
    'href',
    repo.repository_url + '/pull/7',
  );
  await expect(page.getByRole('link', { name: 'Review pull request' })).toHaveAttribute(
    'href',
    repo.repository_url + '/pull/8',
  );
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
  await page.getByLabel('GitHub token').fill('denied');
  await page.getByRole('button', { name: 'Replace credentials' }).click();
  await expect(page.getByText('GitHub denied access.')).toBeVisible();
  await expect(page.getByLabel('GitHub token')).toHaveValue('');
  await page.getByLabel('GitHub token').fill('valid');
  await page.getByRole('button', { name: 'Replace credentials' }).click();
  await expect(page.getByText('Credentials replaced.')).toBeVisible();
  expect(attempts).toEqual([{ github_token: 'denied' }, { github_token: 'valid' }]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
});
