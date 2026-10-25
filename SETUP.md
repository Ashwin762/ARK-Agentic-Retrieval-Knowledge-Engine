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
   Say **"Hey Jarvis"** (the shipped wake word — a genuinely custom "Hey ARK" model is
   deliberately deferred, not half-built; see the design report) or press **SPACE** in that
   console window (push-to-talk, works independently of the wake word) to issue a command.

**The safety rule that matters most:** a spoken "yes" is accepted as consent only for LOW and
MEDIUM risk approvals. For CRITICAL and HIGH risk approvals, voice announces the request for
awareness but never accepts a spoken decision — you must click the approval card on screen.
This is enforced in code (`app/voice_approval.accepts_spoken_consent`), not just worded this
way in a prompt.

Voice holds no capability the web client lacks: every action a spoken command triggers still
goes through the exact same routing, planning, and ASK/DENY/approval gate a typed message does.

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
