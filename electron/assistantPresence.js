// Is the Windows tray assistant (python -m ark) running?
//
// The assistant keeps %USERPROFILE%\.ark\assistant.lock ({"pid", "hotkey",
// "started_at"}; override with ARK_ASSISTANT_LOCK) while it runs -- see
// ark/assistant/presence.py. While that PID is alive, the Electron shell
// releases its push-to-talk hotkey (Control+Alt+Space, the same combo the
// assistant registers exclusively) and pauses its own wake word, so the two
// never fight over the key or the mic. A missing, unreadable or stale (dead
// PID) lock means "not running".
//
// Contains no tool, approval or permission logic.
const fs = require('fs');
const os = require('os');
const path = require('path');

function lockPath(env = process.env) {
  return env.ARK_ASSISTANT_LOCK || path.join(os.homedir(), '.ark', 'assistant.lock');
}

function isPidAlive(pid) {
  if (!Number.isInteger(pid) || pid <= 0) return false;
  try {
    process.kill(pid, 0); // signal 0: existence check only, sends nothing
    return true;
  } catch (e) {
    return e.code === 'EPERM'; // exists, but owned by someone else
  }
}

function readAssistantLock({ file = lockPath(), readFile = fs.readFileSync } = {}) {
  try {
    const data = JSON.parse(readFile(file, 'utf-8'));
    return data && typeof data === 'object' ? data : null;
  } catch {
    return null;
  }
}

function isAssistantRunning({ file = lockPath(), readFile = fs.readFileSync, pidAlive = isPidAlive } = {}) {
  const lock = readAssistantLock({ file, readFile });
  return Boolean(lock && pidAlive(lock.pid));
}

// Calls onChange(running) once at start and then whenever the state flips.
// Returns a stop() function.
function watchAssistant(onChange, { intervalMs = 2000, check = isAssistantRunning, setIntervalFn = setInterval,
  clearIntervalFn = clearInterval } = {}) {
  let last = check();
  onChange(last);
  const timer = setIntervalFn(() => {
    const now = check();
    if (now !== last) {
      last = now;
      onChange(now);
    }
  }, intervalMs);
  return () => clearIntervalFn(timer);
}

module.exports = { lockPath, isPidAlive, readAssistantLock, isAssistantRunning, watchAssistant };
