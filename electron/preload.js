// Minimal bridge exposed to the renderer (the EXISTING, unmodified React
// app). Only resize/expand control plus (Phase 3) read-only voice-event
// forwarding and a push-to-talk toggle signal -- nothing here reaches
// app/ or any tool/approval logic, and nothing here can itself submit a
// task or resolve an approval; it only ever relays events UP from the
// main process's wake-word child process (see wakeWordSupervisor.js) or
// a hotkey press DOWN to the renderer's own existing handlers.
// window.ark is undefined in the plain browser (npm run dev at :5173),
// so every frontend change that reads it is a no-op there.
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('ark', {
  isElectron: true,
  expand: () => ipcRenderer.send('ark:expand'),
  collapse: () => ipcRenderer.send('ark:collapse'),
  // Live panel: shrink to a small always-on-top corner panel that never takes focus,
  // and back. Looks only; nothing here starts, approves or stops a task.
  startPanel: (opts) => ipcRenderer.send('ark:panel-start', { corner: opts && opts.corner }),
  endPanel: () => ipcRenderer.send('ark:panel-end'),
  // Research sources in ARK's own read-only viewer windows (http(s) only; checked in main.js).
  openSource: (p) => ipcRenderer.send('ark:open-source', { url: String((p && p.url) || ''), title: String((p && p.title) || '') }),
  closeSources: () => ipcRenderer.send('ark:close-sources'),
  // event: {"event": "ready"|"state"|"transcript"|"error", ...} -- the
  // exact JSON app/voice_wake_service.py prints, parsed and forwarded by
  // wakeWordSupervisor.js/main.js. Returns an unsubscribe function.
  onVoiceEvent: (callback) => {
    const listener = (_event, payload) => callback(payload);
    ipcRenderer.on('ark:voice-event', listener);
    return () => ipcRenderer.removeListener('ark:voice-event', listener);
  },
  // Fired once per hold-to-talk hotkey press (see main.js's
  // registerPttHotkey) -- the renderer decides what "toggle" means
  // (its own existing startPushToTalk/stopPushToTalk).
  onPttToggle: (callback) => {
    const listener = () => callback();
    ipcRenderer.on('ark:ptt-toggle', listener);
    return () => ipcRenderer.removeListener('ark:ptt-toggle', listener);
  },
  // Read-only status check (e.g. on mount) -- true only if the tray's
  // "Listening for Hey ARK" toggle is currently on.
  getWakeWordStatus: () => ipcRenderer.invoke('ark:get-wake-word-status'),
  // P2 settings / first-run wizard: native folder picker (returns a path or null).
  pickFolder: () => ipcRenderer.invoke('ark:pick-folder'),
  // Demo automation: the desktop notification for a waiting automation card was
  // clicked; the renderer scrolls to (or shows) that card. It never approves anything.
  onOpenAutomationCard: (callback) => {
    const listener = (_event, payload) => callback(payload);
    ipcRenderer.on('ark:open-automation-card', listener);
    return () => ipcRenderer.removeListener('ark:open-automation-card', listener);
  },
});
