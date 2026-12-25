import { test } from 'node:test';
import assert from 'node:assert/strict';
import { client, readSession, running } from '../src/api.ts';

test('POST replay reuses one UUID and body, distinct intent uses new key', async (t) => {
  const attempts = [];
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    attempts.push(init);
    if (attempts.length === 1) throw new Error('connection dropped');
    return Response.json({ status: 'queued' });
  });
  const api = client('synthetic', assert.fail);
  await api.submit('project', { kind: 'analysis' });
  await api.submit('project', { kind: 'analysis' });
  assert.equal(attempts.length, 3);
  assert.equal(attempts[0].body, attempts[1].body);
  const keys = attempts.map((req) => req.headers['Idempotency-Key']);
  assert.match(keys[0], /^[0-9a-f-]{36}$/);
  assert.equal(keys[1], keys[0]);
  assert.notEqual(keys[2], keys[0]);
  for (const request of attempts) {
    assert.equal(request.credentials, 'same-origin');
    assert.equal(request.headers['X-CSRF-Token'], 'synthetic');
    assert.equal(request.headers.Authorization, undefined);
  }
});

test('owner-scoped cursors are encoded; all pages are read', async (t) => {
  t.mock.method(globalThis, 'fetch', async (url) => {
    if (url === '/api/v1/projects') return Response.json({ items: [1], next_cursor: 'a&b' });
    assert.equal(url, '/api/v1/projects?cursor=a%26b');
    return Response.json({ items: [2] });
  });
  assert.deepEqual(await client('app', assert.fail).projects(), [1, 2]);
});

test('poll only live jobs', () => {
  for (const status of ['queued', 'running']) assert.ok(running({ status }));
  for (const status of ['blocked', 'failed', 'succeeded', 'draft_pr']) assert.ok(!running({ status }));
});

test('session bootstrap is uncached and accepts signed-out responses', async (t) => {
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    assert.equal(url, '/api/v1/auth/session');
    assert.equal(init.credentials, 'same-origin');
    assert.equal(init.cache, 'no-store');
    assert.equal(init.redirect, 'error');
    return new Response(null, { status: 401 });
  });
  assert.equal(await readSession(new AbortController().signal), null);
});

test('CSRF applies to every mutation but not reads, and is never retried on rejection', async (t) => {
  let expired = 0;
  let calls = 0;
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    calls++;
    if (init.method === 'GET') {
      assert.equal(init.headers['X-CSRF-Token'], undefined);
      return Response.json({});
    }
    assert.equal(init.headers['X-CSRF-Token'], 'bound-to-session');
    return Response.json({ code: 'csrf_invalid', message: 'Expired' }, { status: 403 });
  });
  const api = client('bound-to-session', () => expired++);
  await api.capabilities();
  await assert.rejects(api.approve('id', 1, 'rules'), /Expired/);
  await assert.rejects(api.logout(), /Expired/);
  assert.equal(expired, 2);
  assert.equal(calls, 3);
});

test('OAuth callback preserves both cookies and never reflects an upstream error', async (t) => {
  const { githubCallback } = await import('../src/app/api/v1/github-callback.ts');
  const GET = (request) => githubCallback(request, '/api/v1/auth/github/callback', '/?auth_error=failed');
  const request = new Request('https://example.org/api/v1/auth/github/callback?code=once&state=bound', {
    headers: { Cookie: 'flow=bound' },
  });
  const proxy = t.mock.method(globalThis, 'fetch', async (url, init) => {
    assert.equal(url.search, '?code=once&state=bound');
    assert.equal(init.headers.cookie, 'flow=bound');
    assert.equal(init.redirect, 'manual');
    return new Response(null, {
      status: 303,
      headers: [
        ['Location', 'https://example.org/'],
        ['Set-Cookie', 'flow=; Max-Age=0; HttpOnly'],
        ['Set-Cookie', 'user=opaque; Secure; HttpOnly'],
      ],
    });
  });
  const response = await GET(request);
  assert.equal(response.status, 303);
  assert.equal(response.headers.get('location'), 'https://example.org/');
  assert.equal(response.headers.getSetCookie().length, 2);
  proxy.mock.mockImplementation(() => { throw new Error(request.url); });
  const failed = await GET(request);
  assert.equal(failed.headers.get('location'), '/?auth_error=failed');
  assert.equal(await failed.text(), '');
});
