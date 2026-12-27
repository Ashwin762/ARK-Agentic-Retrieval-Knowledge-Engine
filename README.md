---
title: ARK Agentic Retrieval Knowledge Engine
emoji: 🧠
colorFrom: blue
colorTo: purple
sdk: docker
app_port: 7860
---

# ARK — Agentic Retrieval & Knowledge Engine

ARK combines hybrid document retrieval, a permission-gated Agent Runtime,
live web search, codebase analysis, and a knowledge graph into one
backend, exposed over a FastAPI HTTP API (`api/main.py`) and a React
frontend (`frontend/`).

This Space runs the backend via the Docker SDK (see the frontmatter
above and `Dockerfile`). For local development, full setup instructions,
and configuration reference, see:

- [`SETUP.md`](./SETUP.md) — local dev setup
- [`DEPLOYMENT.md`](./DEPLOYMENT.md) — deploying this Space (or to
  Render, via `render.yaml`) for real, including required secrets and
  known limitations (ephemeral storage on both platforms' free/default
  tiers)

## Required secrets

This Space needs the following set as **Repository secrets** (Settings →
Variables and secrets), never committed to this repo — see
`DEPLOYMENT.md` for the full list and why.

## Installing ARK on Windows

`ARK-Setup-<version>.exe` installs ARK for your account only (no
administrator rights) into `%LOCALAPPDATA%\ARK`, with Start-menu entries
for **ARK** and **ARK settings and history**, and optionally "Start ARK when
I sign in". The installer is **not code-signed yet**, so Windows SmartScreen
shows "Windows protected your PC": click **More info → Run anyway**. What
signing needs is in [`docs/proposal_packaging.md`](docs/proposal_packaging.md).

On first start ARK downloads its speech and search models once (about
320 MB, with a progress window). Downloads resume if interrupted, and every
file is checksum-verified. After that ARK works offline. Then the
**first-run wizard** opens: microphone test, wake word, watched folders
(none by default), your Groq key (saved in Windows Credential Manager,
never in a file) or a local Ollama model, optional read-only Google, a
short safety note, and a sample command. Everything is changeable later
in **Settings**: tray → Settings, or the Settings button in the window.

**Settings** covers the hotkey, wake word, voice and speed, watched folders,
known apps, language model, Google, **Export diagnostics** (no transcripts,
keys or file contents) and **Clear all data**. The permission policy and
risk tiers are shown read-only.

**Permissions** (Settings → Permissions) set how much ARK does without asking:
- **Profiles:** pick a profile (Cautious, Balanced, Power user), then set any action to *just do it*, *ask first* or *never*.
- **Limits:** a *just do it* can be limited to a list of folders, apps or sites. High-risk actions can only be allowed in Power user, and only with such a list.
- **Temporary permissions:** these last 5–60 minutes or until ARK quits. They are never saved to disk.
- **Confirmation:** every change goes through a confirmation dialog.

The settings live in `%USERPROFILE%\.ark\policy.json`, signed with a key kept in Credential Manager. If the file is edited by hand, ARK falls back to Cautious and the tray says so.

Some rules can't be changed by any setting (see [`docs/proposal_system_control.md`](docs/proposal_system_control.md) section 3):
- Shell, installs, registry, security, sending, payments and credentials always need an on-screen click.
- Permanent delete is refused.
- A spoken "yes" never approves high-risk or critical actions, and the backend enforces this too.
- ARK's tools can't touch ARK's own settings, policy, code or windows.
- Approvals and loosening changes are refused while ARK is clicking or typing.

**Window and device control** (both off by default):
- **`ARK_ALLOW_WINDOW_CONTROL=1`:** lists, focuses, moves, resizes, snaps, minimises/maximises and closes app windows. Windows are chosen by program (`notepad.exe`), never by title, and ARK's own windows and Windows security screens are refused.
- **`ARK_ALLOW_SYSTEM_SETTINGS=1`:** reads Wi-Fi, Bluetooth, focus assist and power mode, and can change them or lock the screen.
- **Undo:** "undo that" puts a window or setting back, unless it was changed since.
- **What still asks:** in the Balanced profile, low-risk changes (move a window, focus assist) just happen. Closing a window, the radios and power mode ask first.
- **After reading untrusted content:** once ARK has read a web page, a document, the screen or window titles in a request, anything above low risk asks first for the rest of that request.

**Files** (`ARK_ALLOW_FILE_OPS=1`, off by default) cover read, create, copy, move, rename, delete and restore:
- **Never overwrites:** a name that's taken becomes "name (2).ext".
- **"Delete" means the Recycle Bin.** ARK refuses, and says why, when an item can't go there: a USB stick, a network drive, a Recycle Bin that's off or too small. It never deletes permanently.
- **Moves to another drive** are copied and checked byte for byte before the original goes to the Recycle Bin.
- **Undo:** "undo that" reverses the newest change, and "redo that" re-does the last undo once. ARK first checks nothing changed since, and the reversal asks for approval like the original action.
- **Protected locations:** ARK's own settings and program folders, and the Startup folder, are refused.

**Rewind** puts back many of ARK's changes at once:
- **Starting one:** say "undo everything since 3 pm", "undo what you did in that request" or "undo everything in this conversation", or use **Rewind to here** in Settings → Activity.
- **The card:** ARK works out in code, not with the AI model, what it will put back, what it will leave alone and why (you changed it since, or it depends on something you changed), and what can't be undone. It shows that on one card.
- **Confirming:** always needs a click; a spoken "yes" isn't enough.
- **While it runs:** each reversal is still checked against your permissions, and other requests wait ("Rewinding, one moment").
- **Afterwards:** Activity shows the rewind as a group, and you can redo it once. Undoing something ARK created moves it to the Recycle Bin; nothing is deleted.

**Uninstall** from Windows Settings → Apps, or Start → ARK → Uninstall ARK.
App files are always removed. You're asked whether to delete your data as
well (settings, indexes, notes, reminders, logs, saved keys); the default
keeps it.

To build the installer: `npm run build` in `frontend/`, then
`venv\Scripts\python.exe installer\build_installer.py` with NSIS 3.x
available (`--makensis <path>` or `ARK_MAKENSIS`). `--ci` builds a small
stub installer that checks the build without the runtimes.

## Running the Windows assistant

A tray assistant for Windows: say **"hey jarvis"** (placeholder wake
word) or hold **Ctrl+Alt+Space**, then speak. ARK transcribes locally, sends the text to the Agent Runtime, and speaks
the answer. It's a client of the backend's Agent API (the same endpoints
the web UI uses), so every action still goes through the Permission
Engine, Approval Manager and Execution Boundary.

```powershell
venv\Scripts\python.exe -m pip install -r requirements.txt
# optional, development only (tests, and the original torch embedding pipeline
# for comparisons -- ARK itself runs embeddings/re-ranking on ONNX Runtime):
venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\ark.cmd            # or double-click ark.cmd: starts everything, no console window
.\ark.cmd doctor     # startup checks: mic, speech model, wake word, backend, LLM key
```

`ark` (`python -m ark`) starts the backend on a free loopback port and,
without waiting for it, the tray, wake word and hotkey (ready in a few
seconds). The backend imports in a few seconds too, and loads the
document-search models (embeddings, cross-encoder) in the background. If you
ask something that needs them before they're ready, ARK says "One moment,
still loading" and answers when it can. Simple commands (time, timers,
volume, opening apps) never wait for them. Startup checks run once the
backend answers. If the backend crashes or hangs, it is restarted with
backoff (at most 3 times a minute) and the tray tells you; if it keeps
failing, ARK says so out loud. **Quit** in the tray stops everything, and
the backend also dies with the launcher if the launcher is killed. Logs:
`logs\ark.log` (launcher and assistant, including `[startup]` stage
timings) and `logs\backend.log`. To run the pieces separately, use
`uvicorn api.main:app --port 8000` and `python -m ark assistant`.

**One backend, one approval queue.** The launcher writes
`%USERPROFILE%\.ark\backend.json` (`port`, `pid`, `started_at`, no
secrets). The Electron window (`npm run electron`) is now ARK's history and
settings view: it attaches to that backend and never starts its own. If ARK
isn't running, it shows **Start ARK first** with a button that starts it.
Approvals raised by voice appear in the window's "Waiting for your approval"
panel, and approving there is noticed by the assistant, which says the
result. While the tray assistant runs, the window also leaves Ctrl+Alt+Space,
the wake word and reminder alerts to it. Stale runtime files (dead PIDs) are
ignored and removed. Build the console once with `npm run build` in
`frontend/`. See `docs/proposal_single_frontend.md`. Manual checks are in
`docs/manual_test_checklist.md`.

- **Tray icon:** grey idle, red listening, amber thinking, green speaking.
  Menu: *Wake word* (on/off), *Pause listening*, *Settings* (opens the
  config file), *Quit*. The tooltip says whether the wake word is active.
- **Wake word:** openWakeWord, offline on the CPU. After the wake word you
  hear a chime, the overlay shows "Listening", and ARK records until you
  stop talking (max 8 s). It is on by default only if the model loads;
  otherwise the hotkey is the only trigger and the tooltip says so. The mic
  stream stays in memory and is closed while the wake word is off or
  listening is paused. To use a custom "hey ARK" model, see
  [`docs/train_hey_ark.md`](docs/train_hey_ark.md).
- **Overlay:** a small always-on-top window (bottom-right) shows what you
  said and the reply, plus the approval card when an action needs one.
- **Approvals:** HIGH/CRITICAL actions are never approved by voice. ARK
  shows the card and says "Please confirm on screen"; only a click on
  Approve/Deny resolves it. For LOW/MEDIUM actions you can hold the hotkey
  and say "yes" or "no", or click the card. Prompts are one sentence
  ("Set volume to 30? Say yes or tap confirm."; HIGH/CRITICAL: "Open
  Notepad? Please confirm on screen."). Saying "cancel" or "never
  mind" denies whatever approval is pending, at any risk level. Blocked
  actions (for example deleting files) are spoken as a refusal.
- **Hotkey conflict:** ARK's Electron shell also binds Ctrl+Alt+Space. Only
  one app can own it; if it's taken, the assistant shows an error and exits.
  Close the shell or pick another hotkey (`ARK_ASSISTANT_HOTKEY=ctrl+alt+a`).

- **Short spoken answers:** the assistant asks ARK for a voice-style reply
  (two sentences, about 40 words, no markdown, tables or links) and
  sanitises it again before speaking. If it had to cut anything it says
  "Details are on screen." The full answer is always in the overlay. The
  web UI's answers are unchanged.
- **Instant commands (no LLM):** time, date, timers ("set a timer for 5
  minutes"), volume, mute, brightness, play/pause/next/previous, and "open
  notepad / calculator / file explorer / chrome / vs code" are matched
  locally (`app/local_intents.py`). They still run through the Permission
  Engine and Execution Boundary: time and date are allowed; the rest ask,
  and as LOW/MEDIUM risk a spoken "yes" works.
- **Known apps:** `config/known_apps.json` lists the apps
  `launch_known_application` may open (LOW, still asks, no arguments, hard
  denylist still applies). Any other app goes through `launch_application`
  (CRITICAL, click to approve).
- **Timers and reminders:** when one is due, the assistant shows a Windows
  toast and says it out loud (after any running turn), then acknowledges it.
- **Speed:** the assistant opts its own process out of Windows power
  throttling (EcoQoS). On a hybrid Intel laptop that roughly halved
  speech-to-text time for this background process. The speech model loads
  from the local cache without contacting the Hugging Face Hub.

**Settings** live in `%USERPROFILE%\.ark\assistant.json` (created on first
run); environment variables override the file:

| Setting | Env var | Default |
|---|---|---|
| `hotkey` | `ARK_ASSISTANT_HOTKEY` | `ctrl+alt+space` |
| `backend_url` | `ARK_BACKEND_URL` | `http://127.0.0.1:8000` |
| `stt_provider` | `ARK_STT_PROVIDER` | `local` (faster-whisper; `groq` sends audio to Groq) |
| `stt_model` / `stt_compute_type` / `stt_device` | `ARK_STT_MODEL` / `ARK_STT_COMPUTE_TYPE` / `ARK_STT_DEVICE` | `base.en` / `int8` / `cpu` |
| `tts_engine` | `ARK_TTS_ENGINE` | `winrt` (Windows speech, kept warm); `pyttsx3` fallback; `piper` local experiments only |
| `tts_voice` / `tts_rate` | `ARK_TTS_VOICE` / `ARK_TTS_RATE` | Windows default voice / `1.15` |
| `piper_voice` | `ARK_PIPER_VOICE` | empty (only with `tts_engine` piper) |
| `max_record_seconds` | — | `15` (hotkey) |
| `wake_word_enabled` | `ARK_WAKEWORD_ENABLED` | `true` (only if the model loads) |
| `wakeword_model` | `ARK_WAKEWORD_MODEL` | `hey_jarvis` (pretrained name or a path to a `.onnx`) |
| `wake_threshold` | `ARK_WAKE_THRESHOLD` | `0.5` |
| `wake_max_record_seconds` / `wake_silence_seconds` | — | `8` / `0.8` |
| `debug` | `ARK_ASSISTANT_DEBUG` | `false` (prints per-turn timings) |
| `log_path` | — | `logs/assistant.jsonl` |

The first run downloads the faster-whisper model once (~150 MB for
`base.en`). The assistant speaks with Windows' built-in speech engine
(WinRT) by default: no download, first audio within a few milliseconds. The
engine comparison is in `docs/tts_study.md`. **Piper is not supported for
distribution** (piper-tts is GPL-3.0-or-later). It still works for local
experiments with `tts_engine` set to `piper` and `piper_voice` set to a
voice's `.onnx` path. If `ARK_AGENT_TOKEN` is set for the
backend, the assistant sends it too; it is read from the environment only
and never written to the config file or logs.

Each turn is logged to `logs/assistant.jsonl` (timestamp, trigger,
transcript, route, decision, tool, risk, status, and `stt_ms` /
`runtime_ms` / `tts_ms` / `total_ms`, plus `first_audio_ms`: end of speech
to the first spoken audio). Each wake detection is logged with its
timestamp and score only. Audio is never stored. The speech model is loaded
and warmed with one silent pass at startup.
All `ARK_ALLOW_*` capability flags stay off unless you turn them on.
