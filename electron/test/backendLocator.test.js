// node --test electron/test/backendLocator.test.js
const test = require('node:test');
const assert = require('node:assert');
const fs = require('fs');
const os = require('os');
const path = require('path');

const { readLiveBackendFile, findLauncherBackend, startLauncher, backendFilePath } = require('../backendLocator');

function tmpFile(content) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'ark-backend-'));
  const file = path.join(dir, 'backend.json');
  if (content !== undefined) fs.writeFileSync(file, content);
  return file;
}

test('live backend.json is read', () => {
  const file = tmpFile(JSON.stringify({ port: 54321, pid: process.pid, started_at: 1 }));
  assert.deepStrictEqual(readLiveBackendFile({ file }), { port: 54321, pid: process.pid, url: 'http://127.0.0.1:54321' });
  assert.ok(fs.existsSync(file));
});

test('stale backend.json (dead pid) is ignored and removed', () => {
  const file = tmpFile(JSON.stringify({ port: 54321, pid: 999999 }));
  assert.strictEqual(readLiveBackendFile({ file, pidAlive: () => false }), null);
  assert.ok(!fs.existsSync(file));
});

test('corrupt or bad-port backend.json is ignored and removed', () => {
  for (const content of ['{nope', JSON.stringify({ port: 'x', pid: process.pid }), JSON.stringify({ port: 70000, pid: process.pid })]) {
    const file = tmpFile(content);
    assert.strictEqual(readLiveBackendFile({ file }), null);
    assert.ok(!fs.existsSync(file));
  }
});

test('missing backend.json -> not running', () => {
  assert.strictEqual(readLiveBackendFile({ file: tmpFile() }), null);
});

test('attaches only when the backend also answers /health', async () => {
  const file = tmpFile(JSON.stringify({ port: 54321, pid: process.pid }));
  assert.strictEqual(await findLauncherBackend({ file, checkHealth: async () => false }), null);
  const found = await findLauncherBackend({ file, checkHealth: async (port) => port === 54321 });
  assert.strictEqual(found.url, 'http://127.0.0.1:54321');
});

test('Start ARK runs the launcher detached (it outlives this window)', () => {
  const calls = [];
  const fake = { unref() { calls.push('unref'); } };
  startLauncher({ root: 'C:\\ARK', exists: () => true, spawnFn: (cmd, args, opts) => { calls.push([cmd, args, opts]); return fake; } });
  const [cmd, args, opts] = calls[0];
  assert.ok(cmd.endsWith(path.join('venv', 'Scripts', 'pythonw.exe')));
  assert.deepStrictEqual(args, ['-m', 'ark']);
  assert.strictEqual(opts.detached, true);
  assert.strictEqual(opts.cwd, 'C:\\ARK');
  assert.strictEqual(calls[1], 'unref');
});

test('ARK_BACKEND_FILE overrides the path', () => {
  assert.strictEqual(backendFilePath({ ARK_BACKEND_FILE: 'C:\\x\\b.json' }), 'C:\\x\\b.json');
});

test('main.js never starts its own backend and quits with its parent', () => {
  const src = fs.readFileSync(path.join(__dirname, '..', 'main.js'), 'utf-8');
  assert.ok(!/new\s+BackendSupervisor\s*\(/.test(src), 'no own backend supervisor');
  assert.ok(!/require\(['"]\.\/backendSupervisor['"]\)/.test(src), 'backendSupervisor not loaded');
  assert.ok(src.includes('findLauncherBackend'), 'attaches to the launcher backend');
  assert.ok(src.includes("url.startsWith('ark://start')"), 'Start ARK button handled');
  assert.ok(/ARK_PARENT_PID/.test(src) && /app\.quit\(\)/.test(src), 'parent watchdog');
  assert.ok(!src.includes('localhost:${BACKEND_PORT}') && !src.includes('BACKEND_PORT'), 'no fixed port 8000');
});

test('run.js hands its PID to Electron; wake-word child gets Electron\'s PID', () => {
  const run = fs.readFileSync(path.join(__dirname, '..', 'run.js'), 'utf-8');
  assert.ok(run.includes('env.ARK_PARENT_PID = String(process.pid)'));
  const wake = fs.readFileSync(path.join(__dirname, '..', 'wakeWordSupervisor.js'), 'utf-8');
  assert.ok(wake.includes('ARK_PARENT_PID: String(process.pid)'));
});
