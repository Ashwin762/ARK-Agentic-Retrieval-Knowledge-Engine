// node --test frontend/src/services/apiBase.test.ts  (Node 23.6+ strips the types)
import test from 'node:test';
import assert from 'node:assert';
import { isLoopbackBackend, resolveApiBase } from './apiBase.ts';

function store(initial: Record<string, string> = {}) {
  const data: Record<string, string> = { ...initial };
  return { getItem: (k: string) => (k in data ? data[k] : null), setItem: (k: string, v: string) => { data[k] = v; }, data };
}

test('uses ?backend= when it is a loopback URL and remembers it', () => {
  const s = store();
  assert.strictEqual(resolveApiBase('?backend=http%3A%2F%2F127.0.0.1%3A54321', s), 'http://127.0.0.1:54321');
  assert.strictEqual(s.data['ark.backendUrl'], 'http://127.0.0.1:54321');
  assert.strictEqual(resolveApiBase('', s), 'http://127.0.0.1:54321');
});

test('never accepts a remote or malformed backend from the query string', () => {
  for (const bad of ['http://evil.example:8000', 'https://127.0.0.1:1', 'http://127.0.0.1', 'javascript:alert(1)',
                     'http://127.0.0.1:54321/x', 'http://127.0.0.1:99999']) {
    assert.strictEqual(isLoopbackBackend(bad), false, bad);
    assert.strictEqual(resolveApiBase(`?backend=${encodeURIComponent(bad)}`, store()), 'http://localhost:8000');
  }
});

test('falls back to the build-time URL, then :8000', () => {
  assert.strictEqual(resolveApiBase('', store(), 'http://localhost:9000'), 'http://localhost:9000');
  assert.strictEqual(resolveApiBase('', null), 'http://localhost:8000');
});
