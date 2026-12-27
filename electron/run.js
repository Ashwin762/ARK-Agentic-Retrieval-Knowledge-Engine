// Thin launcher so `npm run electron` works with no manual env step.
//
// This machine (and some CI/dev setups) has ELECTRON_RUN_AS_NODE set
// globally, which forces ANY Electron binary to run as plain Node
// instead of as Electron -- confirmed live during Phase 1 development
// (see docs/SIRI_ROADMAP.md's Phase 1 report: the fix at the time was
// `env -u ELECTRON_RUN_AS_NODE electron .`, a manual step). This
// script removes that one variable from the environment BEFORE
// spawning the real Electron binary, so the npm script needs no
// manual workaround on this or any similarly-configured machine.
//
// Running `node electron/run.js` itself is unaffected by
// ELECTRON_RUN_AS_NODE either way -- that variable only changes what
// Electron's own binary does, not plain `node`.

const { spawn } = require('child_process');
const path = require('path');

const env = { ...process.env };
delete env.ELECTRON_RUN_AS_NODE;

const electronPath = require('electron');
const projectRoot = path.join(__dirname, '..');

// Electron watches this PID and quits when it's gone (electron/main.js), so
// stopping this launcher -- even forcibly -- never leaves the shell running.
env.ARK_PARENT_PID = String(process.pid);

const child = spawn(electronPath, [projectRoot], { stdio: 'inherit', env });
for (const signal of ['SIGINT', 'SIGTERM', 'SIGBREAK', 'SIGHUP']) { // SIGHUP: console window closed
  process.on(signal, () => { child.kill(); process.exit(0); });
}
child.on('exit', (code) => process.exit(code === null ? 1 : code));
child.on('error', (err) => {
  console.error('Failed to launch Electron:', err);
  process.exit(1);
});
