// Spawns and supervises app/voice_wake_service.py -- the ONLY place in
// this repo that runs continuous wake-word listening for the Electron
// shell, deliberately via Python's sounddevice mic stream in the main
// process (never the renderer's browser SpeechRecognition API, which
// cannot run while the window is hidden in the tray anyway). This module
// is a thin process/protocol bridge only: it forwards parsed JSON events
// up to main.js's callback and writes PTT/QUIT commands down to the
// child's stdin. It holds no tool/capability/permission/approval logic
// of its own.
//
// OFF by default: main.js only calls start() when the user turns on the
// tray's "Listening for Hey ARK" toggle. Nothing opens a microphone
// until that happens.
const { spawn, execFile } = require('child_process');
const path = require('path');
const readline = require('readline');

const REPO_ROOT = path.join(__dirname, '..');
const PYTHON_EXE = path.join(REPO_ROOT, 'venv', 'Scripts', 'python.exe');

class WakeWordSupervisor {
  constructor(onEvent) {
    this.child = null;
    this.running = false;
    this.onEvent = onEvent || (() => {});
  }

  get isRunning() {
    return !!this.child;
  }

  start() {
    if (this.child) return;
    this.running = true;
    this.child = spawn(PYTHON_EXE, ['-m', 'app.voice_wake_service'], {
      cwd: REPO_ROOT,
      windowsHide: true,
      // app/parent_watchdog.py: the service exits if this Electron process
      // dies without stopping it, so it can never outlive the shell.
      env: { ...process.env, ARK_PARENT_PID: String(process.pid) },
    });

    const rl = readline.createInterface({ input: this.child.stdout });
    rl.on('line', (line) => {
      let event;
      try {
        event = JSON.parse(line);
      } catch {
        return; // never crash the shell over a malformed/partial line
      }
      this.onEvent(event);
    });

    this.child.stderr.on('data', (d) => {
      process.stderr.write(`[wake-word] ${d}`);
    });

    this.child.on('exit', (code) => {
      const wasRunning = this.running;
      this.child = null;
      if (wasRunning) {
        this.onEvent({ event: 'error', message: `Wake-word listener exited unexpectedly (code=${code}).` });
      }
    });
  }

  stop() {
    this.running = false;
    if (!this.child) return;
    try {
      this.child.stdin.write('QUIT\n');
    } catch {
      // process may already be gone
    }
    const pid = this.child.pid;
    if (process.platform === 'win32' && pid) {
      execFile('taskkill', ['/pid', String(pid), '/T', '/F'], () => {});
    } else if (this.child) {
      this.child.kill();
    }
    this.child = null;
  }
}

module.exports = { WakeWordSupervisor };
