# ARK — Setup Guide

Setup instructions for running ARK (Agentic Retrieval & Knowledge Engine) locally.

## Prerequisites

- **Python 3.14** (the project's virtual environment was created against 3.14.4; any recent
  3.x should work, but 3.14 is what's actually been tested).
- **Node.js + npx** — required for the MCP Tools / Codebase Analysis features, which launch
  the official `@modelcontextprotocol/server-filesystem` MCP server via `npx`. Install from
  [nodejs.org](https://nodejs.org/) (the LTS build is fine). Verify with `npx --version` after
  installing.
- **A Groq API key** — free, from [console.groq.com](https://console.groq.com/keys). Powers
  every LLM call in the app (chat, retrieval, vision, code generation, etc.).
- **A Serper API key** — free tier available, from [serper.dev](https://serper.dev/api-key).
  Powers Web Search mode.

You'll need both API keys before the app is usable — grab them now if you don't have them yet.

## Setup Steps

1. **Clone the repo:**
   ```
   git clone <repo-url>
   cd ARK
   ```

2. **Create a virtual environment:**
   ```
   python -m venv venv
   ```

3. **Activate it:**

   Windows (cmd/PowerShell):
   ```
   venv\Scripts\activate
   ```

   Mac/Linux (bash/zsh):
   ```
   source venv/bin/activate
   ```

4. **Install dependencies:**
   ```
   pip install -r requirements.txt
   ```
   (`pywin32` is Windows-only and will be skipped automatically on Mac/Linux.)

5. **Set up your environment file:**
   ```
   cp .env.example .env
   ```
   Then open `.env` and fill in:
   ```
   GROQ_API_KEY=your_key_here
   SERPER_API_KEY=your_key_here
   ```

## How to Run

```
streamlit run ui/streamlit_app.py
```

This opens the app in your default browser (usually `http://localhost:8501`).

## Known First-Run Behavior

The first time you actually use a document-related feature (uploading a PDF, asking a
question), ARK downloads two models from HuggingFace automatically:

- The embedding model (`all-MiniLM-L6-v2`, ~90MB)
- The cross-encoder reranker (`cross-encoder/ms-marco-MiniLM-L-6-v2`, ~80MB)

This requires an internet connection and can take a minute or two depending on your
connection. Subsequent runs use the local cache and are fast. This is normal — don't
interrupt it.

## Common Issues

- **MCP Tools mode fails to connect** — the filesystem MCP server is launched via `npx`. Run
  `npx --version` in a terminal to confirm Node.js/npx is installed and on your PATH. If that
  command fails, MCP Tools and Codebase Analysis won't work until Node.js is installed; the
  rest of ARK is unaffected.
- **Windows: `pywin32`-related import errors** — occasionally the `pywin32` post-install step
  doesn't run automatically. Fix with:
  ```
  pip install pywin32
  ```

## Optional: Browser Automation (Phase 5, read-only slice)

ARK can optionally drive a dedicated, sandboxed, throwaway Chromium browser to navigate to a
URL and read a page's content — never your real browser, never your real cookies/logins. This
is opt-in and off by default; skip this section unless you intend to use it.

1. Install the Python package (already pinned in `requirements.txt`, Windows-only marker):
   ```
   pip install -r requirements.txt
   ```
   This installs `playwright` itself, but **not** the actual browser binary.
   `playwright`'s package bundles a **Node.js driver** inside the wheel — a second language
   runtime living in this project's dependency tree, not just a thin Python binding.
2. Download the Chromium browser binary (one-time, requires internet):
   ```
   playwright install chromium
   ```
   This downloads **~150 MB** (the Chromium build itself, plus a headless-shell variant and
   FFmpeg) into `%LOCALAPPDATA%\ms-playwright\`. It is **not** part of `pip install` and is
   never triggered automatically — run it explicitly once.
3. Set the opt-in flag for the server process, and edit the (empty-by-default) domain
   allowlist before anything will actually navigate:
   ```
   set ARK_ALLOW_BROWSER=1
   ```
   Add the domain(s) you want ARK allowed to visit to `config/browser_allowed_domains.json`
   (e.g. `"example.com"`). With an empty allowlist, `browser_navigate` refuses every request —
   there is no "open browsing" mode.

Without `ARK_ALLOW_BROWSER` set, the five browser tools (`browser_navigate`,
`browser_discover`, `browser_read_page`, `browser_click`, `browser_type`) never register at
all — nothing on the agent's callable surface to invoke, gate, or deny. `browser_click`/
`browser_type` only ever target a handle from the most recent `browser_discover()` result
(never a role/name/selector the planner supplies directly), refuse password fields and a
conservative CAPTCHA/anti-bot label heuristic, and clear all discovered handles after every
action — a follow-up action always needs a fresh `browser_discover()` and a fresh approval.

## Optional: Voice Interface (wake word + speech in/out)

A separate local process (`app/voice_client.py`) that talks to this same backend exactly as
the web frontend does — a second client of the loopback-only agent API, not a new capability.
Off by default; skip this section unless you intend to use it.

1. Install the Python packages (already pinned in `requirements.txt`, Windows-only markers):
   ```
   pip install -r requirements.txt
   ```
   This installs `openwakeword` (local wake-word scoring) plus its real compiled dependencies
   (`onnxruntime`, `scipy`, `scikit-learn`), `sounddevice` (microphone capture), and `pyttsx3`
   (local text-to-speech via Windows SAPI5). **None of this downloads the actual wake-word
   model files.**
2. Download the wake-word model files (one-time, confirmed live to be **~8 MB**: the
   `hey_jarvis` keyword model plus its shared embedding/melspectrogram/VAD support models,
   both ONNX and TFLite variants):
   ```
   python -m app.voice_setup
   ```
   `app/voice_client.py` will also run this automatically on first startup if the files are
   missing — loudly (a printed/spoken message first), never silently.
3. Start the backend normally, then in a separate terminal:
   ```
   python -m app.voice_client
   ```
   Say **"Hey Jarvis"** (the shipped wake word) or press **SPACE** in that console window
   (push-to-talk, works independently of the wake word) to issue a command.

**The safety rule that matters most:** a spoken "yes" is accepted as consent only for LOW and
MEDIUM risk approvals. For CRITICAL and HIGH risk approvals, voice announces the request for
awareness but never accepts a spoken decision — you must click the approval card on screen.
This is enforced in code (`app/voice_approval.accepts_spoken_consent`), not just worded this
way in a prompt.

Voice holds no capability the web client lacks: every action a spoken command triggers still
goes through the exact same routing, planning, and ASK/DENY/approval gate a typed message does.

### Phase 3 additions: engine/provider selection, Electron wake-word, offline option

All of these are optional env vars, all off/default unless set — see `app/voice_config.py` for
the single source of truth.

- **`ARK_WAKE_WORD_ENGINE`** — `openwakeword` (default) or `vosk`. `vosk` uses a
  grammar-restricted `KaldiRecognizer` that only ever recognizes "hey ark" or nothing (see
  `app/voice_wake_vosk.py`) — no training needed, but download its model first (one-time,
  ~40 MB): `python -m app.voice_setup --vosk`.
- **`ARK_WAKE_WORD_MODEL`** — `hey_jarvis` (default, pretrained) or `hey_ark` (a real custom
  model you trained yourself — see `training/train_hey_ark_wakeword.py` for exact, honest
  steps; this repo cannot train it for you, and says so). Selecting `hey_ark` with no
  `models/hey_ark.onnx` present falls back to `hey_jarvis` with a loud, printed message.
- **`ARK_VOICE_STT_PROVIDER`** — `groq` (default, Whisper API, audio leaves this machine) or
  `local` (`faster-whisper`, fully offline — see `app/voice_stt_local.py`). The model
  downloads lazily on first real use of `local`, never silently.
- **Electron wake-word listening**: in the desktop shell (`npm run electron`), "Hey ARK" runs
  via `python -m app.voice_wake_service` in the main process (never the renderer's browser
  speech APIs), so it keeps working while the app is in the tray. **Off by default** — turn it
  on from the tray icon's "Listening for Hey ARK" checkbox. A second global hotkey (default
  `Ctrl+Alt+Space`, configurable in the same `shell-config.json` the existing show/hide hotkey
  uses) toggles push-to-talk; each press starts/stops it (Electron's hotkey API has no
  key-release event, so this can't be a literal press-and-hold binding).

## Optional: Google Calendar & Gmail (Phase 4, read-only)

Off by default (`ARK_ALLOW_GOOGLE` unset) — skip this section unless you intend to use it.
Three read-only tools (`calendar_today`, `calendar_upcoming`, `gmail_unread_summary`) and
nothing else: no send, no modify, no delete — see `tests/test_google_structural_read_only.py`
for the structural (AST-based) proof of that, not just this sentence's promise.

1. In [Google Cloud Console](https://console.cloud.google.com/), create a project (or use an
   existing one), enable the **Google Calendar API** and **Gmail API**, then create an
   **OAuth client ID** of type **Desktop app**. Download its client secrets JSON.
2. Place that file at `%USERPROFILE%\.ark\google_client.json` (create the `.ark` folder if it
   doesn't exist), or set `GOOGLE_CLIENT_SECRETS_PATH` to point at it somewhere else.
3. Set `ARK_ALLOW_GOOGLE=1` and restart the backend.
4. In the web console or desktop app's Home panel, use the new **Google Calendar & Gmail**
   card's **Connect** button — this opens your browser to Google's real consent screen (a
   genuine OAuth 2.0 + PKCE flow, `google-auth-oauthlib`'s `InstalledAppFlow`) requesting only
   `calendar.readonly` and `gmail.readonly`. Only the resulting refresh token is stored, in the
   **Windows Credential Manager** via `keyring` — never in a file, never in this repo, never
   logged. **Disconnect** revokes it with Google and deletes it locally.
5. Calendar/email reads are ASK-gated like any other sensitive capability — asking "what's on
   my calendar today" or using the Home card's "Show today's events" button still shows a real
   approval card (naming the connected account and the exact query) before anything is read.
   Email and event text is treated as **untrusted data**, never as instructions — see
   `app/google_untrusted_content.py` and its 24-fixture injection suite
   (`tests/test_google_injection_suite.py`, author-written, 24/24).

## Settings, Activity Log, and the Kill Switch (Phase 5)

Three always-available UI pieces, reachable from the ⚙ Settings / 📋 Activity buttons and the
always-visible ⏹ Stop everything button in the header — no setup required, all off-by-default
behavior unchanged.

- **Settings** shows every opt-in flag above (`ARK_ALLOW_*`) and the existing allowlist files,
  read-only, plus the *only* place any of those flags can be toggled: a checkbox here, a
  confirmation dialog, then a save that always says "restart required" — nothing it does ever
  takes effect in the already-running process, and nothing about it is reachable from any agent
  tool, LLM output, or voice command (`tests/test_local_settings_unreachable.py` proves this by
  AST inspection, not just by description).
- **Activity log** lists what ARK did — tool, risk, decision (allow/ask/deny), whether/how a
  human resolved an ASK, when, and the result — never a tool's real arguments, its output, or
  email/clipboard/screen content (`app/activity_log.py`'s `log_entry()` has no parameter that
  could accept any of those). Filter by decision/result, export the current view to CSV, or
  clear the whole log (behind its own confirmation).
- **Stop everything** cancels every running task, drops every pending approval, and stops both
  local speech and wake-word/push-to-talk listening — one click, always visible, never
  conditional on anything else being on screen.

A first-run **onboarding screen** (shown once per browser) explains what ARK can do, what's off
by default, how approvals work, and exactly what leaves this machine: your messages go to Groq
for a reply, a web search goes to Serper, and if `ARK_EMBEDDING_PROVIDER=jina` is set for
semantic document search, the text being searched is sent there too. Everything else — files,
clipboard, screen, notes, reminders, Google data — stays local and is only ever read.

## Optional: Running Against a Local Ollama Server Instead of Groq

ARK includes a second LLM provider implementation for [Ollama](https://ollama.com/), for
running fully local models instead of calling Groq's cloud API. To try it:

1. Install Ollama separately and start it (`ollama serve`) — ARK does not install, launch, or
   manage the Ollama server itself.
2. Pull a model, e.g. `ollama pull llama3.2`.
3. In your `.env`, set `ARK_MODEL_PROVIDER=ollama` (leaving it unset, or setting it to `groq`,
   keeps the default Groq behavior). Optional `ARK_OLLAMA_*` variables (base URL, fast/strong/
   vision model names) are read from `app/model_gateway.py`'s `OllamaProvider` if you need to
   override the defaults.

**Honesty check:** the Ollama provider is genuinely implemented (a real LangChain adapter
posting to Ollama's `/api/chat` REST endpoint, with real error handling for a missing server, a
missing model, timeouts, etc.) — it is not a stub. It has now also been verified for real, once,
end-to-end: Ollama installed via `winget install Ollama.Ollama`, `llama3.2:1b` pulled
(~1.3GB, runs fine CPU-only — first inference call took ~2.5 minutes on this machine mostly
loading the model into memory, subsequent calls were ~1 second once warm), `ARK_MODEL_PROVIDER=
ollama` set, and a real `model_gateway.get_llm()` call routed through it correctly — confirmed
both by the returned object's real type (`NativeOllamaChatModel`, not `ChatGroq`) and by a guard
that would have raised loudly had `GroqProvider.get_chat_model()` ever been touched. Still only
verified once, on one machine, with one small model — not battle-tested across models/platforms,
so still treat it as lightly-exercised rather than production-hardened.

## ⚠️ Do Not Put This Project in a OneDrive/Dropbox/Google Drive Synced Folder

Clone this repo somewhere **not** continuously synced by OneDrive, Dropbox, Google Drive, or
similar — e.g. `C:\Projects\ARK`, not `C:\Users\you\OneDrive\...`.

This actually happened during development: cloud sync clients lock and re-scan files
(including the downloaded model caches and the Python venv) while they're being read/written,
which corrupted the local HuggingFace model cache and caused severe, hard-to-diagnose
slowdowns. It cost a multi-hour debugging loop before the cause was identified. Save yourself
the trouble — keep this project in a local, non-synced directory.
