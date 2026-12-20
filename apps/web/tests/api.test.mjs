import { test } from 'node:test';
import assert from 'node:assert/strict';
import { client, running } from '../src/api.ts';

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
  assert.equal(attempts[0].headers.Authorization, 'Bearer synthetic');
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
