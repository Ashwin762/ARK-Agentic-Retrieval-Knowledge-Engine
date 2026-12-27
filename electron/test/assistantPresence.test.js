// node --test electron/test  (run from the repo root; also run by
// tests/test_electron_assistant_presence.py in the Python fast suite)
const test = require('node:test');
const assert = require('node:assert');
const fs = require('fs');
const os = require('os');
const path = require('path');

const { isAssistantRunning, isPidAlive, lockPath, watchAssistant } = require('../assistantPresence');

function tmpLock(content) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'ark-presence-'));
  const file = path.join(dir, 'assistant.lock');
  if (content !== undefined) fs.writeFileSync(file, content);
  return file;
}

test('no lock file -> assistant not running', () => {
  assert.strictEqual(isAssistantRunning({ file: tmpLock() }), false);
});

test('lock with a live pid -> running', () => {
  const file = tmpLock(JSON.stringify({ pid: process.pid, hotkey: 'ctrl+alt+space' }));
  assert.strictEqual(isAssistantRunning({ file }), true);
});

test('stale lock (dead pid) -> not running', () => {
  const file = tmpLock(JSON.stringify({ pid: 999999 }));
  assert.strictEqual(isAssistantRunning({ file, pidAlive: () => false }), false);
});

test('corrupt lock -> not running', () => {
  assert.strictEqual(isAssistantRunning({ file: tmpLock('{not json') }), false);
});

test('isPidAlive rejects junk', () => {
  assert.strictEqual(isPidAlive(undefined), false);
  assert.strictEqual(isPidAlive(-1), false);
  assert.strictEqual(isPidAlive(process.pid), true);
});

test('ARK_ASSISTANT_LOCK overrides the path', () => {
  assert.strictEqual(lockPath({ ARK_ASSISTANT_LOCK: 'C:\\x\\a.lock' }), 'C:\\x\\a.lock');
});

test('watchAssistant reports the initial state and every change', () => {
  const states = [true, true, false, true];
  let tick;
  const seen = [];
  const stop = watchAssistant((running) => seen.push(running), {
    check: () => states.shift(),
    setIntervalFn: (fn) => { tick = fn; return 1; },
    clearIntervalFn: () => {},
  });
  tick(); tick(); tick();
  stop();
  assert.deepStrictEqual(seen, [true, false, true]);
});

// The shell's hotkey handling, driven against a fake globalShortcut: the
// push-to-talk combo is released while the assistant runs and restored after.
test('electron main.js releases and restores the push-to-talk hotkey', () => {
  const src = fs.readFileSync(path.join(__dirname, '..', 'main.js'), 'utf-8');
  const start = src.indexOf('function onAssistantPresence');
  const end = src.indexOf('function setWakeWordEnabled');
  const pttStart = src.indexOf('function registerPttHotkey');
  const pttEnd = src.indexOf('async function pollApprovals');
  assert.ok(start > 0 && end > start && pttStart > 0 && pttEnd > pttStart);

  const registered = new Set();
  const globalShortcut = {
    register: (combo) => { registered.add(combo); return true; },
    unregister: (combo) => registered.delete(combo),
    isRegistered: (combo) => registered.has(combo),
  };
  const ctx = {
    globalShortcut, registered, console: { log() {}, error() {} },
    config: { pttHotkey: 'Control+Alt+Space', wakeWordEnabled: false },
    DEFAULT_PTT_HOTKEY: 'Control+Alt+Space',
    assistantRunning: false, wakeWordSupervisor: null, paused: false, mainWindow: null,
    updateTrayIndicator() {}, saveConfig() {}, setBarMode() {}, currentMode: 'bar',
  };
  const vm = require('vm');
  vm.createContext(ctx);
  vm.runInContext(`${src.slice(pttStart, pttEnd)}\n${src.slice(start, end)}\n` +
    'this.registerPttHotkey = registerPttHotkey; this.onAssistantPresence = onAssistantPresence;', ctx);

  ctx.registerPttHotkey();
  assert.ok(registered.has('Control+Alt+Space'));
  ctx.onAssistantPresence(true);
  assert.ok(!registered.has('Control+Alt+Space'), 'hotkey released while the assistant runs');
  ctx.registerPttHotkey();
  assert.ok(!registered.has('Control+Alt+Space'), 'never re-registered while the assistant runs');
  ctx.onAssistantPresence(false);
  assert.ok(registered.has('Control+Alt+Space'), 'restored once the assistant quits');
});
