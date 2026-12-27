// One backend for the whole product (P1.5, docs/proposal_single_frontend.md
// Option A): the Electron window never starts its own backend. The ARK
// launcher (python -m ark) writes %USERPROFILE%\.ark\backend.json
// ({"port", "pid", "started_at"}; override with ARK_BACKEND_FILE) for the
// backend it supervises. This module finds that backend -- PID alive AND
// /health answering -- or reports that ARK isn't running. A stale file (dead
// PID) is ignored and removed. Also starts the launcher for the
// "Start ARK" button.
//
// Contains no tool, approval or permission logic.
const fs = require('fs');
const os = require('os');
const path = require('path');
const http = require('http');
const { spawn } = require('child_process');
const { isPidAlive } = require('./assistantPresence');

const REPO_ROOT = path.join(__dirname, '..');

function backendFilePath(env = process.env) {
  return env.ARK_BACKEND_FILE || path.join(os.homedir(), '.ark', 'backend.json');
}

function readLiveBackendFile({ file = backendFilePath(), readFile = fs.readFileSync, unlink = fs.unlinkSync,
  pidAlive = isPidAlive } = {}) {
  let data;
  try {
    data = JSON.parse(readFile(file, 'utf-8'));
  } catch (e) {
    if (e && e.code === 'ENOENT') return null;
    data = null;
  }
  const port = data && Number(data.port);
  if (data && Number.isInteger(port) && port > 0 && port < 65536 && pidAlive(data.pid)) {
    return { port, pid: data.pid, url: `http://127.0.0.1:${port}` };
  }
  try { unlink(file); } catch { /* already gone */ }
  return null;
}

function checkHealth(port, { timeoutMs = 1500, get = http.get } = {}) {
  return new Promise((resolve) => {
    const req = get({ host: '127.0.0.1', port, path: '/health', timeout: timeoutMs }, (res) => {
      res.resume();
      resolve(res.statusCode >= 200 && res.statusCode < 300);
    });
    req.on('error', () => resolve(false));
    req.on('timeout', () => { req.destroy(); resolve(false); });
  });
}

// -> {port, pid, url} for a live, healthy launcher backend, else null.
async function findLauncherBackend(opts = {}) {
  const found = readLiveBackendFile(opts);
  if (!found) return null;
  const healthy = await (opts.checkHealth || checkHealth)(found.port);
  return healthy ? found : null;
}

// Where the launcher lives. Installed (P2 installer): this file is at
// <ARK>\window\resources\app\electron, Python at <ARK>\python, code at
// <ARK>\app. Dev checkout: the repo's venv.
function launcherCommand({ here = __dirname, env = process.env, exists = fs.existsSync } = {}) {
  const installRoot = env.ARK_INSTALL_ROOT || path.resolve(here, '..', '..', '..', '..');
  const installedPython = path.join(installRoot, 'python', 'pythonw.exe');
  if (exists(installedPython) && exists(path.join(installRoot, 'app', 'ark_install.json'))) {
    return { cmd: installedPython, cwd: path.join(installRoot, 'app') };
  }
  const repo = path.resolve(here, '..');
  const pythonw = path.join(repo, 'venv', 'Scripts', 'pythonw.exe');
  return { cmd: exists(pythonw) ? pythonw : path.join(repo, 'venv', 'Scripts', 'python.exe'), cwd: repo };
}

// The "Start ARK" button: the launcher runs on its own (detached), so it
// keeps running if this window closes -- it is the product, the window is a view.
function startLauncher({ spawnFn = spawn, root, exists = fs.existsSync, here = __dirname, env = process.env } = {}) {
  const target = root
    ? { cmd: path.join(root, 'venv', 'Scripts', exists(path.join(root, 'venv', 'Scripts', 'pythonw.exe')) ? 'pythonw.exe' : 'python.exe'), cwd: root }
    : launcherCommand({ here, env, exists });
  const child = spawnFn(target.cmd, ['-m', 'ark'], { cwd: target.cwd, detached: true, stdio: 'ignore', windowsHide: true });
  if (child && typeof child.unref === 'function') child.unref();
  return child;
}

module.exports = { backendFilePath, readLiveBackendFile, checkHealth, findLauncherBackend, startLauncher, launcherCommand };
