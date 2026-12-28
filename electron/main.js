// ARK desktop shell -- Phase 1 of docs/SIRI_ROADMAP.md.
//
// Wraps the existing React console (built, unmodified output of
// `npm run build` in frontend/) in a tray app with a global hotkey and a
// small always-on-top command bar that can expand to the full console.
// Also starts/supervises the existing backend command
// (`venv\Scripts\python.exe -m uvicorn api.main:app --port 8000`,
// unchanged from DEMO_START.md).
//
// Deliberately contains NO tool/capability/permission/approval logic of
// its own -- see docs/SIRI_ROADMAP.md section 4. The only thing this file
// does with approvals is read the existing, already-public GET
// /api/v1/agent/approvals endpoint to decide whether to show an OS
// notification; it never approves, denies, or otherwise acts on one.
const { app, BrowserWindow, Tray, Menu, globalShortcut, nativeImage, Notification, ipcMain, screen, dialog } = require('electron');
const path = require('path');
const fs = require('fs');

// P1.5: one backend for the whole product. The window attaches to the ARK
// launcher's backend (~/.ark/backend.json) and never starts its own;
// (The old electron/backendSupervisor.js was removed in P2.)
const { findLauncherBackend, startLauncher } = require('./backendLocator');
const { isPidAlive } = require('./assistantPresence');
const { startStaticServer, STATIC_PORT } = require('./staticServer');
const { WakeWordSupervisor } = require('./wakeWordSupervisor');
const { watchAssistant } = require('./assistantPresence');

// Shell pages (starting, error, "Start ARK first") in the saved theme. Looks only.
const SHELL_THEMES = {
  dark: { bg: '#0F1113', text: '#ECEAE4', muted: '#A9ADB3', accent: '#ECEAE4', btn: '#ECEAE4', btnText: '#0F1113' },
  black: { bg: '#000000', text: '#ECEAE4', muted: '#A9ADB3', accent: '#ECEAE4', btn: '#ECEAE4', btnText: '#0F1113' },
  navy: { bg: '#0d1426', text: '#e8edf7', muted: '#b9c3dd', accent: '#56e3ff', btn: '#1e7b4a', btnText: '#ffffff' },
};
function shellTheme() {
  try {
    const file = process.env.ARK_SETTINGS_FILE || path.join(require('os').homedir(), '.ark', 'settings.json');
    const theme = ((JSON.parse(fs.readFileSync(file, 'utf8')) || {}).display || {}).theme;
    return SHELL_THEMES[theme] || SHELL_THEMES.dark;
  } catch {
    return SHELL_THEMES.dark;
  }
}

// Verification-only, gated behind ARK_SCREENSHOT_MODE=1 (never set by a
// normal launch). Lets the real app grant itself a fake mic device so a
// Listening-state screenshot can be captured without real hardware --
// mirrors the same Chromium flags this repo's own Python Playwright
// verification script already used for the plain web console.
if (process.env.ARK_SCREENSHOT_MODE === '1') {
  app.commandLine.appendSwitch('use-fake-device-for-media-stream');
  app.commandLine.appendSwitch('use-fake-ui-for-media-stream');
}

const BAR_SIZE = { width: 440, height: 620 };
const CONSOLE_SIZE = { width: 1100, height: 760 };
const DEFAULT_HOTKEY = 'Control+Space';
// Hold-to-talk default. NOTE, stated plainly rather than faked: Electron's
// globalShortcut API only ever fires on key-DOWN -- there is no OS-level
// key-up event it exposes, so this cannot be a literal "hold the key while
// speaking, release to stop" like a native push-to-talk binding. Each press
// toggles the EXISTING renderer push-to-talk capture (ark:ptt-toggle ->
// useJarvisVoice's startPushToTalk/stopPushToTalk, unchanged) on, then a
// second press (or the existing silence/hard-cap cutoff) ends it.
const DEFAULT_PTT_HOTKEY = 'Control+Alt+Space';

const CONFIG_PATH = path.join(app.getPath('userData'), 'shell-config.json');

function loadConfig() {
  try {
    const raw = fs.readFileSync(CONFIG_PATH, 'utf-8');
    const parsed = JSON.parse(raw);
    return {
      hotkey: typeof parsed.hotkey === 'string' && parsed.hotkey.trim() ? parsed.hotkey : DEFAULT_HOTKEY,
      pttHotkey: typeof parsed.pttHotkey === 'string' && parsed.pttHotkey.trim() ? parsed.pttHotkey : DEFAULT_PTT_HOTKEY,
      startWithWindows: Boolean(parsed.startWithWindows),
      wakeWordEnabled: Boolean(parsed.wakeWordEnabled), // OFF by default -- see docs/SIRI_ROADMAP.md
    };
  } catch {
    return { hotkey: DEFAULT_HOTKEY, pttHotkey: DEFAULT_PTT_HOTKEY, startWithWindows: false, wakeWordEnabled: false };
  }
}

function saveConfig(cfg) {
  try {
    fs.mkdirSync(path.dirname(CONFIG_PATH), { recursive: true });
    fs.writeFileSync(CONFIG_PATH, JSON.stringify(cfg, null, 2));
  } catch (e) {
    console.error('[ark-shell] failed to save config:', e);
  }
}

let config = loadConfig();
let mainWindow = null;
let tray = null;
let paused = false;
let currentMode = 'bar'; // 'bar' | 'console' | 'panel'
let backendPort = null; // the launcher's backend, or null while ARK isn't running
let backendWatchTimer = null;
let parentWatchTimer = null;
let startRequested = false;
// P2: the tray assistant opens this window on a page ("--open=settings" /
// "--open=setup"); the console reads it from the URL hash.
const OPEN_PAGES = new Set(['settings', 'setup', 'history']);
function pageFromArgv(argv) {
  const arg = (argv || []).find((a) => typeof a === 'string' && a.startsWith('--open='));
  const page = arg ? arg.slice('--open='.length) : null;
  return OPEN_PAGES.has(page) ? page : null;
}
let pendingPage = pageFromArgv(process.argv);
let startRequestedAt = 0;
const START_TIMEOUT_MS = 120000;
let wakeWordSupervisor = null;
// True while the Windows tray assistant (python -m ark) is running -- see
// electron/assistantPresence.js. It owns Ctrl+Alt+Space and the mic then,
// so this shell releases its push-to-talk hotkey and pauses its wake word.
let assistantRunning = false;
let stopAssistantWatch = null;
let approvalPollTimer = null;
let reminderPollTimer = null;
const notifiedApprovalIds = new Set();
const notifiedReminderIds = new Set();

// Mirrors useJarvisVoice's VoiceState -- updated from the wake-word
// child process's own JSON events (see wakeWordSupervisor.js), not
// guessed. Drives the tray tooltip's mic-active indicator.
let voiceState = 'idle';
let lastRawWakeState = null; // the Python helper's own state string, pre-mapping

function onWakeWordEvent(event) {
  if (event.event === 'state') {
    // Manual barge-in for the wake-word path: the Python helper is about
    // to start a bounded capture (wake word just fired) -- cut off any
    // reply ARK is still speaking so it never talks over the user. Fires
    // once per fresh capture (transition INTO 'capturing'), fire-and-forget.
    if (event.state === 'capturing' && lastRawWakeState !== 'capturing') {
      fetch(`http://127.0.0.1:${backendPort}/api/v1/voice/stop-speaking`, { method: 'POST' }).catch(() => {});
    }
    lastRawWakeState = event.state;
    voiceState = event.state === 'capturing' || event.state === 'transcribing' ? 'listening' : event.state;
  } else if (event.event === 'error') {
    lastRawWakeState = null;
    voiceState = 'idle';
  }
  updateTrayIndicator();
  if (mainWindow) {
    mainWindow.webContents.send('ark:voice-event', event);
  }
}

function updateTrayIndicator() {
  if (!tray) return;
  const listening = Boolean(wakeWordSupervisor && wakeWordSupervisor.isRunning);
  const micActive = listening && voiceState !== 'idle';
  const base = (paused ? 'ARK (paused)' : 'ARK') + (assistantRunning ? ' -- voice handled by the ARK tray assistant' : '');
  if (!listening) {
    tray.setToolTip(base);
  } else if (micActive) {
    tray.setToolTip(`${base} -- mic active (${voiceState})`);
  } else {
    tray.setToolTip(`${base} -- listening for "Hey ARK"`);
  }
}

// Called once at startup and whenever the tray assistant starts or stops.
function onAssistantPresence(running) {
  assistantRunning = running;
  if (running) {
    if (globalShortcut.isRegistered(config.pttHotkey)) globalShortcut.unregister(config.pttHotkey);
    if (globalShortcut.isRegistered(DEFAULT_PTT_HOTKEY)) globalShortcut.unregister(DEFAULT_PTT_HOTKEY);
    if (wakeWordSupervisor && wakeWordSupervisor.isRunning) wakeWordSupervisor.stop();
    console.log('[ark-shell] tray assistant is running: push-to-talk hotkey released, wake word paused');
  } else {
    registerPttHotkey();
    if (wakeWordSupervisor && config.wakeWordEnabled && !wakeWordSupervisor.isRunning) wakeWordSupervisor.start();
    console.log('[ark-shell] tray assistant stopped: push-to-talk hotkey restored');
  }
  updateTrayIndicator();
}

function setWakeWordEnabled(enabled) {
  config.wakeWordEnabled = enabled;
  saveConfig(config);
  if (enabled && !assistantRunning) {
    wakeWordSupervisor.start();
  } else {
    wakeWordSupervisor.stop();
    voiceState = 'idle';
  }
  if (tray) tray.setContextMenu(buildTrayMenu());
  updateTrayIndicator();
  if (mainWindow) {
    mainWindow.webContents.send('ark:voice-event', { event: 'service_toggled', running: enabled });
  }
}

function barBounds() {
  const display = screen.getPrimaryDisplay();
  const { width: sw } = display.workAreaSize;
  return {
    x: Math.round((sw - BAR_SIZE.width) / 2),
    y: 80,
    width: BAR_SIZE.width,
    height: BAR_SIZE.height,
  };
}

function consoleBounds() {
  const display = screen.getPrimaryDisplay();
  const { width: sw, height: sh } = display.workAreaSize;
  return {
    x: Math.round((sw - CONSOLE_SIZE.width) / 2),
    y: Math.round((sh - CONSOLE_SIZE.height) / 2),
    width: CONSOLE_SIZE.width,
    height: CONSOLE_SIZE.height,
  };
}

function setBarMode() {
  if (!mainWindow) return;
  currentMode = 'bar';
  mainWindow.setResizable(false);
  mainWindow.setAlwaysOnTop(true, 'floating');
  mainWindow.setBounds(barBounds());
}

function setConsoleMode() {
  if (!mainWindow) return;
  currentMode = 'console';
  mainWindow.setAlwaysOnTop(false);
  mainWindow.setResizable(true);
  mainWindow.setBounds(consoleBounds());
}

// Live panel (Research with ARK and plan runs): the same window, shrunk to a small
// always-on-top panel in a top corner. It never takes keyboard focus (not focusable,
// and it gives focus back), can be dragged by its body, and returns to its previous
// size and place afterwards -- shown without taking focus either.
const PANEL_SIZE = { width: 360, height: 300 };
let panelRestore = null;

function setPanelMode(corner) {
  if (!mainWindow || currentMode === 'panel') return;
  panelRestore = { mode: currentMode, bounds: mainWindow.getBounds() };
  currentMode = 'panel';
  const wa = screen.getDisplayMatching(mainWindow.getBounds()).workArea;
  const x = corner === 'top-left' ? wa.x + 16 : wa.x + wa.width - PANEL_SIZE.width - 16;
  mainWindow.setFocusable(false);
  if (mainWindow.isFocused()) mainWindow.blur();
  mainWindow.setResizable(false);
  mainWindow.setAlwaysOnTop(true, 'floating');
  mainWindow.setBounds({ x, y: wa.y + 16, width: PANEL_SIZE.width, height: PANEL_SIZE.height });
  if (!mainWindow.isVisible()) mainWindow.showInactive();
}

function endPanelMode() {
  if (!mainWindow || currentMode !== 'panel') return;
  const restore = panelRestore || { mode: 'console' };
  panelRestore = null;
  mainWindow.setFocusable(true);
  if (restore.mode === 'bar' || !restore.bounds) {
    if (restore.mode === 'bar') setBarMode();
    else setConsoleMode();
  } else {
    currentMode = 'console';
    mainWindow.setAlwaysOnTop(false);
    mainWindow.setResizable(true);
  }
  if (restore.bounds) {
    // exactly where and how big it was; at fractional display scaling a set size can
    // come back 1 px off, so it is corrected once (otherwise the window grows every run)
    const want = restore.bounds;
    mainWindow.setBounds(want);
    const got = mainWindow.getBounds();
    if (got.width !== want.width || got.height !== want.height || got.x !== want.x || got.y !== want.y) {
      mainWindow.setBounds({ x: want.x - (got.x - want.x), y: want.y - (got.y - want.y),
                             width: want.width - (got.width - want.width), height: want.height - (got.height - want.height) });
    }
  }
  mainWindow.showInactive();
  mainWindow.moveTop();
}

// Sources the research shows, and the briefing's Open buttons: ARK's own read-only
// viewer windows (sandboxed, their own session, no downloads, no pop-ups), so ARK
// never opens tabs in the user's browser and closes only windows it opened.
const sourceWindows = new Set();
const MAX_SOURCE_WINDOWS = 6;

function allowedSourceUrl(url) {
  let u;
  try { u = new URL(url); } catch { return false; }
  if (u.protocol !== 'https:' && u.protocol !== 'http:') return false;
  const local = ['127.0.0.1', 'localhost', '[::1]'].includes(u.hostname);
  if (local) {
    return Boolean(backendPort) && u.port === String(backendPort) && u.pathname.startsWith('/api/v1/agent/research/');
  }
  return true;
}

function openSourceWindow(payload) {
  const url = String((payload && payload.url) || '');
  if (!allowedSourceUrl(url)) return;
  if (sourceWindows.size >= MAX_SOURCE_WINDOWS) {
    const oldest = sourceWindows.values().next().value;
    if (oldest && !oldest.isDestroyed()) oldest.close();
  }
  const wa = screen.getPrimaryDisplay().workArea;
  const idx = sourceWindows.size;
  const win = new BrowserWindow({
    width: Math.min(860, wa.width - 80), height: Math.min(660, wa.height - 80),
    x: wa.x + 40 + idx * 36, y: wa.y + 60 + idx * 36,
    show: false, autoHideMenuBar: true, title: String((payload && payload.title) || 'Source').slice(0, 120),
    backgroundColor: shellTheme().bg,
    webPreferences: { sandbox: true, contextIsolation: true, nodeIntegration: false, plugins: true,
                      partition: 'ark-sources' },
  });
  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  win.webContents.on('will-navigate', (e, next) => { if (!allowedSourceUrl(next)) e.preventDefault(); });
  win.once('ready-to-show', () => { if (!win.isDestroyed()) win.showInactive(); });
  win.on('page-title-updated', (e) => e.preventDefault());
  win.on('closed', () => sourceWindows.delete(win));
  sourceWindows.add(win);
  win.loadURL(url).catch(() => {});
}

function closeSourceWindows() {
  for (const win of Array.from(sourceWindows)) {
    if (!win.isDestroyed()) win.close();
  }
  sourceWindows.clear();
}

function toggleVisibility() {
  if (!mainWindow) return;
  if (mainWindow.isVisible() && !mainWindow.isMinimized()) {
    mainWindow.hide();
  } else {
    if (currentMode !== 'console') setBarMode();
    mainWindow.show();
    mainWindow.focus();
  }
}

function showLoadingScreen() {
  if (!mainWindow) return;
  const c = shellTheme();
  const html = `<!doctype html><html><head><meta charset="utf-8"><title>ARK</title>
  <style>
    body { margin:0; font-family: -apple-system, Segoe UI, sans-serif; background:${c.bg}; color:${c.text}; height:100vh; display:flex; align-items:center; justify-content:center; }
    .box { text-align:center; }
    .orb { width:56px; height:56px; margin:0 auto 16px; border-radius:50%; background:radial-gradient(circle at 35% 30%, ${c.accent}, ${c.bg} 70%); box-shadow:0 0 24px ${c.accent}88; animation:pulse 1.6s ease-in-out infinite; }
    @keyframes pulse { 0%,100% { transform:scale(1); opacity:0.85; } 50% { transform:scale(1.08); opacity:1; } }
    p { font-size: 13px; color:${c.muted}; }
  </style></head><body><div class="box"><div class="orb"></div><p>Starting ARK backend...</p></div></body></html>`;
  mainWindow.loadURL('data:text/html;charset=utf-8,' + encodeURIComponent(html));
}

function showErrorScreen(message) {
  if (!mainWindow) return;
  const c = shellTheme();
  const safe = String(message).replace(/[<>&]/g, (c) => ({ '<': '&lt;', '>': '&gt;', '&': '&amp;' }[c]));
  const html = `<!doctype html><html><head><meta charset="utf-8"><title>ARK</title>
  <style>
    body { margin:0; font-family: -apple-system, Segoe UI, sans-serif; background:${c.bg}; color:${c.text}; height:100vh; display:flex; align-items:center; justify-content:center; }
    .box { max-width: 420px; padding: 24px; text-align:center; }
    h1 { font-size: 16px; color:${c.accent}; margin-bottom: 12px; }
    p { font-size: 13px; line-height:1.5; color:${c.muted}; }
  </style></head><body><div class="box">
    <h1>ARK backend could not start</h1>
    <p>${safe}</p>
    <p>Fix the issue above, then reopen ARK from the tray icon.</p>
  </div></body></html>`;
  mainWindow.loadURL('data:text/html;charset=utf-8,' + encodeURIComponent(html));
}

function createWindow() {
  mainWindow = new BrowserWindow({
    ...barBounds(),
    frame: false,
    alwaysOnTop: true,
    resizable: false,
    show: false,
    backgroundColor: shellTheme().bg,   // no flash of another colour before the page paints
    icon: path.join(__dirname, 'assets', 'icon.png'),
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  mainWindow.on('close', (e) => {
    if (!app.isQuitting) {
      e.preventDefault();
      mainWindow.hide();
    }
  });
  mainWindow.webContents.on('will-navigate', handleShellNavigation);

  loadConsoleUrl();
}

function loadConsoleUrl() {
  if (!backendPort) {
    showStartArkScreen();
    return;
  }
  // The console reads ?backend= (loopback only) for its API base URL.
  const backend = encodeURIComponent(`http://127.0.0.1:${backendPort}`);
  const hash = pendingPage ? `#${pendingPage}` : '';
  pendingPage = null;
  // Demo voice: `demo_start --intro` shows the intro on the first load of this run
  const intro = process.env.ARK_FORCE_INTRO === '1' && !introShown ? '&intro=1' : '';
  introShown = true;
  const demoName = (process.env.ARK_DEMO_NAME || '').trim().slice(0, 40);
  const name = demoName ? `&name=${encodeURIComponent(demoName)}` : '';
  mainWindow.loadURL(`http://localhost:${STATIC_PORT}/?backend=${backend}${intro}${name}${hash}`);
}
let introShown = false;

function showStartArkScreen() {
  if (!mainWindow) return;
  const c = shellTheme();
  const starting = startRequested;
  const html = `<!doctype html><html><head><meta charset="utf-8"><title>ARK</title>
  <style>
    body { margin:0; font-family: -apple-system, Segoe UI, sans-serif; background:${c.bg}; color:${c.text}; height:100vh; display:flex; align-items:center; justify-content:center; }
    .box { max-width: 380px; padding: 24px; text-align:center; }
    h1 { font-size: 16px; color:${c.accent}; margin-bottom: 10px; }
    p { font-size: 13px; line-height:1.5; color:${c.muted}; }
    a.btn { display:inline-block; margin-top:14px; padding:9px 18px; border-radius:6px; background:${c.btn}; color:${c.btnText}; text-decoration:none; font-size:13px; }
  </style></head><body><div class="box">
    <h1>${starting ? 'Starting ARK...' : 'Start ARK first'}</h1>
    <p>${starting ? 'This window connects as soon as ARK is ready.' : 'This window shows the history and settings of ARK. It needs the ARK app (tray assistant and engine) to be running.'}</p>
    ${starting ? '' : '<a class="btn" href="ark://start">Start ARK</a>'}
  </div></body></html>`;
  mainWindow.loadURL('data:text/html;charset=utf-8,' + encodeURIComponent(html));
}

// Attach to the launcher's backend when it's up; show "Start ARK first" when it isn't.
async function refreshBackend() {
  if (startRequested && !backendPort && Date.now() - startRequestedAt > START_TIMEOUT_MS) {
    startRequested = false; // the launcher didn't come up: offer the button again
    console.error('[ark-shell] ARK did not start within 2 minutes; see logs\ark.log');
    if (mainWindow) showStartArkScreen();
  }
  const found = await findLauncherBackend();
  const port = found ? found.port : null;
  if (port === backendPort) return;
  backendPort = port;
  console.log(port ? `[ark-shell] attached to the ARK backend on port ${port}` : '[ark-shell] ARK backend not running');
  if (port) startRequested = false;
  if (mainWindow) loadConsoleUrl();
}

// "Start ARK" button (ark://start link on the start screen).
function handleShellNavigation(event, url) {
  if (typeof url === 'string' && url.startsWith('ark://start')) {
    event.preventDefault();
    if (!startRequested) {
      startRequested = true;
      startRequestedAt = Date.now();
      startLauncher();
      console.log('[ark-shell] starting the ARK launcher');
    }
    showStartArkScreen();
  }
}

function buildTrayMenu() {
  return Menu.buildFromTemplate([
    { label: 'Open ARK', click: () => { toggleVisibility(); if (mainWindow && !mainWindow.isVisible()) toggleVisibility(); } },
    { type: 'separator' },
    {
      label: paused ? 'Resume ARK' : 'Pause ARK',
      click: () => {
        paused = !paused;
        tray.setContextMenu(buildTrayMenu());
        tray.setToolTip(paused ? 'ARK (paused)' : 'ARK');
      },
    },
    {
      label: 'Start with Windows',
      type: 'checkbox',
      checked: config.startWithWindows,
      click: (menuItem) => {
        config.startWithWindows = menuItem.checked;
        saveConfig(config);
        app.setLoginItemSettings({ openAtLogin: config.startWithWindows });
      },
    },
    {
      // OFF by default (see loadConfig) -- continuous mic listening only
      // ever starts because the user explicitly checked this.
      label: 'Listening for Hey ARK',
      type: 'checkbox',
      checked: config.wakeWordEnabled,
      click: (menuItem) => setWakeWordEnabled(menuItem.checked),
    },
    { type: 'separator' },
    {
      label: 'Quit',
      click: () => {
        app.isQuitting = true;
        app.quit();
      },
    },
  ]);
}

function createTray() {
  const icon = nativeImage.createFromPath(path.join(__dirname, 'assets', 'icon.png'));
  tray = new Tray(icon);
  tray.setToolTip('ARK');
  tray.setContextMenu(buildTrayMenu());
  tray.on('click', toggleVisibility);
}

function registerHotkey() {
  globalShortcut.unregisterAll();
  const ok = globalShortcut.register(config.hotkey, () => {
    if (paused) return;
    toggleVisibility();
  });
  if (!ok) {
    console.error(`[ark-shell] failed to register hotkey '${config.hotkey}'; falling back to ${DEFAULT_HOTKEY}`);
    if (config.hotkey !== DEFAULT_HOTKEY) {
      config.hotkey = DEFAULT_HOTKEY;
      saveConfig(config);
      globalShortcut.register(DEFAULT_HOTKEY, () => { if (!paused) toggleVisibility(); });
    }
  }
  registerPttHotkey();
}

function registerPttHotkey() {
  if (assistantRunning) return; // the tray assistant owns this combo
  const ok = globalShortcut.register(config.pttHotkey, () => {
    if (paused || !mainWindow) return;
    // Each press TOGGLES the renderer's own existing push-to-talk
    // capture (see DEFAULT_PTT_HOTKEY's comment for why this can't be a
    // true hold binding) -- show the window so the command-bar state
    // indicator is visible while recording.
    if (mainWindow.isVisible() && mainWindow.isMinimized() === false) {
      // already visible, leave it as-is
    } else if (currentMode !== 'console') {
      setBarMode();
      mainWindow.show();
    }
    mainWindow.webContents.send('ark:ptt-toggle');
  });
  if (!ok) {
    console.error(`[ark-shell] failed to register push-to-talk hotkey '${config.pttHotkey}'; falling back to ${DEFAULT_PTT_HOTKEY}`);
    if (config.pttHotkey !== DEFAULT_PTT_HOTKEY) {
      config.pttHotkey = DEFAULT_PTT_HOTKEY;
      saveConfig(config);
      globalShortcut.register(DEFAULT_PTT_HOTKEY, () => {
        if (!paused && mainWindow) mainWindow.webContents.send('ark:ptt-toggle');
      });
    }
  }
}

async function pollApprovals() {
  // The tray assistant shows its own card + prompt; one notifier, not two.
  if (paused || !backendPort || assistantRunning) return;
  try {
    const res = await fetch(`http://127.0.0.1:${backendPort}/api/v1/agent/approvals?status=pending`);
    if (!res.ok) return;
    const pending = await res.json();
    for (const approval of pending) {
      const id = approval.approval_id || approval.id;
      if (!id || notifiedApprovalIds.has(id)) continue;
      notifiedApprovalIds.add(id);
      if (Notification.isSupported()) {
        const n = new Notification({
          title: 'ARK needs your approval',
          body: `${approval.tool_name || 'An action'} is waiting for you to approve or deny it.`,
        });
        n.on('click', () => {
          if (mainWindow) {
            setConsoleMode();
            mainWindow.show();
            mainWindow.focus();
          }
        });
        n.show();
      }
    }
  } catch {
    // Backend not reachable yet (starting up) -- silently retry next tick.
  }
}

async function pollDueReminders() {
  // The tray assistant toasts + speaks due reminders and acknowledges them;
  // while it holds the alert lease (app/alert_owner.py) this window only lists
  // them in the console, never notifies. The lease (not the lock file) decides,
  // so the hand-off back to this window is automatic when the assistant stops.
  if (paused || !backendPort) return;
  try {
    const ownerRes = await fetch(`http://127.0.0.1:${backendPort}/api/v1/agent/reminders/owner`);
    if (ownerRes.ok && (await ownerRes.json()).owner === 'assistant') return;
  } catch {
    return; // backend unreachable: nothing to announce anyway
  }
  try {
    const res = await fetch(`http://127.0.0.1:${backendPort}/api/v1/agent/reminders/due`);
    if (!res.ok) return;
    const due = await res.json();
    for (const reminder of due) {
      const id = reminder.id;
      if (!id || notifiedReminderIds.has(id)) continue;
      notifiedReminderIds.add(id);
      // Deliberately does NOT call /acknowledge here -- doing so would
      // make the console's own toast (same /reminders/due endpoint)
      // never see this reminder if Electron's poll ran first, and the
      // task explicitly wants BOTH the Electron notification AND the
      // console toast to fire for the same reminder. notifiedReminderIds
      // (this process's own in-memory set) is what stops Electron from
      // showing the SAME reminder twice; acknowledging on the backend is
      // left to a human dismissing it in the console (or clicking this
      // native notification, below), which is the real "I saw this" signal.
      if (Notification.isSupported()) {
        const n = new Notification({
          title: 'ARK reminder',
          body: reminder.text || 'Reminder',
        });
        n.on('click', () => {
          fetch(`http://127.0.0.1:${backendPort}/api/v1/agent/reminders/${id}/acknowledge`, { method: 'POST' }).catch(() => {});
          if (mainWindow) {
            setConsoleMode();
            mainWindow.show();
            mainWindow.focus();
          }
        });
        n.show();
      }
    }
  } catch {
    // Backend not reachable yet (starting up) -- silently retry next tick.
  }
}

// ── demo automation: tick automations while ARK is open ─────────────────
// Automations run only while ARK is open: this poll is their only clock (there is no
// background service). A tick can only PREPARE a plan card; the card waits for a click.
let automationPollTimer = null;
const notifiedAutomationCards = new Set();

async function pollAutomations() {
  if (paused || !backendPort) return;
  try {
    const res = await fetch(`http://127.0.0.1:${backendPort}/api/v1/agent/automations/tick`, { method: 'POST' });
    if (!res.ok) return;
    const out = await res.json();
    for (const card of out.waiting || []) {
      if (!card.task_id || notifiedAutomationCards.has(card.task_id) || card.status !== 'waiting') continue;
      notifiedAutomationCards.add(card.task_id);
      if (!Notification.isSupported()) continue;
      // Fixed wording built from the automation's own (validated) name and a count --
      // never a file name.
      const n = new Notification({ title: 'ARK automation', body: `${card.reason} A plan card is waiting for you.` });
      n.on('click', () => {
        if (!mainWindow) return;
        setConsoleMode();
        mainWindow.show();
        mainWindow.focus();
        mainWindow.webContents.send('ark:open-automation-card', { task_id: card.task_id });
      });
      n.show();
    }
  } catch {
    // backend starting or stopped: try again next tick
  }
}

app.whenReady().then(async () => {
  const gotLock = app.requestSingleInstanceLock();
  if (!gotLock) {
    app.quit();
    return;
  }
  app.on('second-instance', (_event, argv) => {
    const page = pageFromArgv(argv);
    if (mainWindow) {
      if (page && backendPort) {
        pendingPage = page;
        setConsoleMode();
        loadConsoleUrl();
      }
      mainWindow.show();
      mainWindow.focus();
    }
  });

  if (process.env.ARK_SCREENSHOT_MODE === '1') {
    const { session } = require('electron');
    session.defaultSession.setPermissionRequestHandler((_wc, _permission, callback) => callback(true));
  }

  // Quit with the process that started us (electron/run.js sets
  // ARK_PARENT_PID), so stopping `npm run electron` never leaves this shell
  // -- or the wake-word child it owns -- running on its own.
  const parentPid = Number(process.env.ARK_PARENT_PID);
  if (Number.isInteger(parentPid) && parentPid > 0) {
    parentWatchTimer = setInterval(() => {
      if (!isPidAlive(parentPid)) {
        console.log('[ark-shell] parent process exited; quitting');
        app.isQuitting = true;
        app.quit();
      }
    }, 2000);
  }

  createWindow();
  createTray();
  // Before any hotkey registration, so the shell never grabs Ctrl+Alt+Space
  // while the tray assistant already owns it.
  stopAssistantWatch = watchAssistant(onAssistantPresence);
  registerHotkey();
  app.setLoginItemSettings({ openAtLogin: config.startWithWindows });

  wakeWordSupervisor = new WakeWordSupervisor(onWakeWordEvent);
  if (config.wakeWordEnabled && !assistantRunning) wakeWordSupervisor.start();
  updateTrayIndicator();

  ipcMain.on('ark:expand', () => setConsoleMode());
  ipcMain.on('ark:collapse', () => setBarMode());
  ipcMain.on('ark:panel-start', (_e, p) => setPanelMode(p && p.corner === 'top-left' ? 'top-left' : 'top-right'));
  ipcMain.on('ark:panel-end', () => endPanelMode());
  ipcMain.on('ark:open-source', (_e, p) => openSourceWindow(p));
  ipcMain.on('ark:close-sources', () => closeSourceWindows());
  const { session } = require('electron');
  session.fromPartition('ark-sources').on('will-download', (e) => e.preventDefault());
  ipcMain.handle('ark:get-wake-word-status', () => Boolean(wakeWordSupervisor && wakeWordSupervisor.isRunning));
  // P2: folder picker for watched folders. Returns only the path the user chose;
  // the backend still validates it before saving.
  ipcMain.handle('ark:pick-folder', async () => {
    const result = await dialog.showOpenDialog(mainWindow, { properties: ['openDirectory'] });
    return result.canceled || !result.filePaths.length ? null : result.filePaths[0];
  });

  try {
    await startStaticServer(STATIC_PORT);
  } catch (e) {
    createWindow(); // ensure window exists before showing error
    showErrorScreen(
      `${e.message} (run "npm run build" in frontend/, then reopen ARK.)`
    );
    mainWindow.show();
    return;
  }

  showLoadingScreen();
  mainWindow.show();
  await refreshBackend();
  if (!backendPort) showStartArkScreen();
  if (backendPort && process.env.ARK_SCREENSHOT_MODE === '1') {
    mainWindow.webContents.once('did-finish-load', () => {
      require('./screenshotHarness').run(mainWindow, { setBarMode, setConsoleMode, tray });
    });
  }
  backendWatchTimer = setInterval(refreshBackend, 3000);

  approvalPollTimer = setInterval(pollApprovals, 3000);
  reminderPollTimer = setInterval(pollDueReminders, 3000);
  automationPollTimer = setInterval(pollAutomations, 3000);
});

app.on('window-all-closed', () => {
  // Tray app: closing the window never quits the app (see the 'close'
  // handler above); this only fires on an actual app.quit().
});

app.on('before-quit', () => {
  app.isQuitting = true;
  globalShortcut.unregisterAll();
  if (approvalPollTimer) clearInterval(approvalPollTimer);
  if (reminderPollTimer) clearInterval(reminderPollTimer);
  if (automationPollTimer) clearInterval(automationPollTimer);
  if (backendWatchTimer) clearInterval(backendWatchTimer);
  if (parentWatchTimer) clearInterval(parentWatchTimer);
  if (wakeWordSupervisor) wakeWordSupervisor.stop();
  if (stopAssistantWatch) stopAssistantWatch();
  closeSourceWindows();
});
