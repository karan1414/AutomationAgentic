// TLS termination in front of the real Next rewrite, FastAPI and disposable PostgreSQL.
import { createServer } from 'node:https';
import { request } from 'node:http';
import { readFileSync } from 'node:fs';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const { chromium } = createRequire(new URL('../../apps/web/package.json', import.meta.url))('playwright');
const [key, cert] = process.argv.slice(2).map(path => readFileSync(path));
const proxy = createServer({key, cert}, (req, res) => {
  const upstream = request({
    hostname: '127.0.0.1', port: 3942, path: req.url, method: req.method,
    headers: {...req.headers, 'x-forwarded-proto': 'https'},
  }, reply => {
    // A Playwright route does not intercept subsequent hops of an HTTP redirect.
    if (req.url === '/api/v1/auth/github/start') {
      const url = new URL(reply.headers.location);
      assert.equal(url.origin, 'https://github.com');
      assert.equal(url.searchParams.get('code_challenge_method'), 'S256');
      const callback = new URL(url.searchParams.get('redirect_uri'));
      assert.equal(callback.origin, origin);
      callback.searchParams.set('state', url.searchParams.get('state'));
      callback.searchParams.set('code', 'simulated');
      reply.headers.location = callback.href;
    }
    res.writeHead(reply.statusCode, reply.headers);
    reply.pipe(res);
  });
  upstream.on('error', () => { res.writeHead(502); res.end(); });
  req.pipe(upstream);
});
const origin = 'https://127.0.0.1:3943';
await new Promise(resolve => proxy.listen(3943, '127.0.0.1', resolve));
const browser = await chromium.launch({executablePath:process.env.PLAYWRIGHT_EXECUTABLE_PATH});
try {
  const page = await browser.newPage({ignoreHTTPSErrors:true});
  await page.goto(origin);
  const login = page.getByRole('link',{name:'Continue with GitHub'});
  await login.click({timeout:8000});
  const logout = page.getByRole('button',{name:'Sign out'});
  await logout.waitFor();
  await page.reload();
  await logout.waitFor();
  const [cookie] = (await page.context().cookies()).filter(c=>c.name==='__Host-aa_session');
  assert.ok(cookie.httpOnly && cookie.secure && cookie.sameSite==='Lax');
  await page.getByRole('button', {name:'New project'}).click();
  await page.route('https://github.com/apps/fixture/installations/new**', route => {
    const state = new URL(route.request().url()).searchParams.get('state');
    assert.ok(state);
    return route.fulfill({status:303, headers:{location:origin+'/api/v1/github/setup?installation_id=1&state='+state}});
  });
  await page.getByRole('button', {name:'Install GitHub App'}).click();
  await page.getByText(/GitHub App installed/).waitFor();
  await page.getByLabel('Base branch').waitFor();
  assert.equal(await page.getByLabel('Base branch').inputValue(), 'main');
  assert.equal(await page.locator('select[name=github_repo_id]').inputValue(), '42');
  await page.getByLabel('Project name').fill('Pilot project');
  await page.getByLabel('Staging URL').fill('https://staging.example.org/login');
  await page.getByRole('button', {name:'Connect and analyse'}).click();
  const project = page.getByRole('heading', {name:'Pilot project'});
  await project.waitFor();
  await page.reload();
  await page.getByRole('button', {name:/Pilot project/}).click();
  await project.waitFor();
  await logout.click();
  await login.waitFor();
  await page.context().addCookies([cookie]);
  assert.equal((await page.request.get(origin+'/api/v1/auth/session')).status(),401);
  console.log('HTTPS OAuth redirect, session restore, cookie flags, installation, discovery, create, reopen, logout and replay passed');
} finally {
  await browser.close();
  proxy.close();
}
