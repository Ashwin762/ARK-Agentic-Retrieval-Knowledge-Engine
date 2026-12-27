# Proposal: one desktop product — what happens to the Electron shell?

**Status:** decision needed. Nothing is deleted on `feat/product-p1`. For
now the Electron shell gives up its push-to-talk hotkey and pauses its
wake word while the tray assistant runs (`electron/assistantPresence.js`),
so the two can run side by side without conflicts.

## Today there are two desktop entry points

| | Tray assistant (`ark`, Python) | Electron shell (`npm run electron`) |
|---|---|---|
| Starts the backend | yes, free loopback port, supervised, dies with the launcher | yes, fixed port 8000, own supervisor |
| Voice | hold-to-talk (real key-up), wake word, local STT, spoken replies | toggle-to-talk (Electron can't see key-up), browser STT |
| Approvals | overlay card + short spoken prompt | full web approval card |
| Everything else | — | the whole React console: chat, evidence, trace, activity log, settings, Google card, kill switch, onboarding |
| Size | Python only | Electron (~100 MB) + Node + a `frontend` build |

Running both today means **two backends** (8000 and the launcher's port),
two trays, and two Approval Managers: an approval made in one window is
invisible to the other.

## Option A (recommended): Electron becomes the settings and history window

The tray assistant is the product. Its tray menu gets **Open ARK**, which
shows the Electron window pointed at the launcher's backend. Electron stops
owning the backend, the hotkeys, the mic and the tray.

**Pros**
- One backend and one Approval Manager: a voice request's approval can also
  be clicked in the full console.
- Keeps everything already built in the React console (activity log,
  settings, Google card, kill switch, onboarding) with no rewrite.
- Voice stays in the stack that does it best (real hold-to-talk, local STT,
  power-throttling fix).

**Cons**
- Still ships Electron and a frontend build (download size, two runtimes).
- The launcher has to pass the port to Electron, and the window needs a
  small "backend URL" handshake instead of the hard-coded 8000.
- Two processes to keep in step on quit (the launcher would own Electron's
  lifetime, like it owns the backend's now).

**Files affected**
- `ark/assistant/tray.py`: add an "Open ARK" menu item.
- `ark/launcher.py`: start/stop the window process with `--backend-url`.
- `electron/main.js`: no backend supervisor, no global hotkeys, no wake
  word, no tray in "window mode"; take the backend URL from argv; quit when
  the launcher quits.
- `electron/backendSupervisor.js` (removed in P2), `electron/wakeWordSupervisor.js`: unused
  in window mode, so removed later.
- `electron/staticServer.js`: serve the console, keep the port free.
- `frontend/src/services/api.ts`: backend base URL from a query parameter
  instead of `:8000`.
- `README.md`, `DEMO_START.md`, `SETUP.md`: one way to start ARK.
- Tests: `tests/test_electron_voice_never_approves.py` (file list),
  `electron/test/*`, plus a launcher test for the window process.

## Option B: retire Electron

The tray assistant plus its overlay is the whole desktop product. History
and settings would open the existing web console in the user's normal
browser (`http://127.0.0.1:<port>`) from the tray.

**Pros**
- One runtime (Python), much smaller install, nothing to keep in step.
- The browser console already works against the same backend.

**Cons**
- The console opens in a browser tab, not an app window, which feels less
  like one product.
- The web console's own voice mode then competes with the assistant for
  the mic unless it is hidden when the tray assistant runs.
- Loses Electron-only touches: "Start with Windows" (would move to the
  launcher, a shortcut in shell:startup) and native notifications for
  approvals (the tray already toasts).

**Files affected**
- Delete `electron/`, the `electron` script and dependency in
  `package.json`, and `package-lock.json` entries.
- `ark/assistant/tray.py`: "Open console" uses `webbrowser.open` with the
  backend port; add "Start with Windows".
- `api/main.py` or a static mount: serve `frontend/dist` from the backend
  so one port does both.
- `frontend/`: hide browser voice mode when the tray assistant is running
  (a `/api/v1/assistant/status` endpoint or the same presence idea).
- Docs and tests: remove the Electron ones (`tests/test_electron_*`,
  `electron/test/*`).

## Recommendation

**Option A** if the full console window matters to users; it keeps every
existing screen and removes the duplicate backend. **Option B** if install
size and simplicity matter more than having an app window. Either way, the
first step is the same: the launcher owns the one backend, and the window or
browser only ever talks to that port.

Tell me which one, and I'll do it on a follow-up branch without touching
permission policy or risk tiers.
