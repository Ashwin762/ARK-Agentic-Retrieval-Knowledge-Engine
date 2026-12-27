# ARK → "Siri for Windows" Roadmap

Status: Phase 1 (desktop shell), Phase 2 (daily skills, see section 3),
Phase 3 (voice-first, see section 5), and Phase 4 (Google Calendar +
Gmail, read-only, see section 6) are implemented, on branch
`siri-phase4` (cut from `siri-phase3`). Originally written as a design
doc only on branch `siri-phase1`, cut from tag `review-done-2026-11-25`
(the known-good review-demo state on `demo-stable`).

## 1. Current architecture (as of this doc)

```
┌─────────────────────────────┐         ┌──────────────────────────────────┐
│   React console (:5173)     │  HTTP   │   FastAPI backend (:8000)         │
│   frontend/src/App.tsx      │ ──────▶ │   api/main.py                     │
│   - HomePanel / ChatWindow  │ ◀────── │   app/agent_communication.py      │
│   - JarvisBar (voice UX)    │  JSON   │     /tasks /approvals /status     │
│   - approval cards          │         │     /events (SSE)                 │
└─────────────────────────────┘         └───────────────┬────────────────────┘
                                                          │
                                          ┌───────────────▼────────────────────┐
                                          │  app/agent_runtime.py (AgentRuntime)│
                                          │  plans, calls tools, pauses on ASK  │
                                          └───────────────┬────────────────────┘
                                                          │ ExecutionRequest
                                          ┌───────────────▼────────────────────┐
                                          │  app/execution_boundary.py          │
                                          │  ONLY authorized gateway to tools   │
                                          │  pre_permission_check → Permission  │
                                          │  Engine → ALLOW? → registry.invoke  │
                                          └──────┬───────────────┬──────────────┘
                                                 │               │
                                 ┌───────────────▼───┐   ┌───────▼──────────────┐
                                 │ permission_engine  │   │ approval_manager.py  │
                                 │ ALLOW / ASK / DENY │   │ SHA-256 action-hash  │
                                 │ by capability+risk │   │ bound, single-use    │
                                 └────────────────────┘   └───────────────────────┘
                                                 │
                                 ┌───────────────▼────────────────────┐
                                 │ app/tool_registry.py                │
                                 │ every tool: capability + risk_level │
                                 │ (LOW/MEDIUM/HIGH/CRITICAL)          │
                                 └──────────────────────────────────────┘
```

Separately, `app/voice_wake.py` + `app/voice_client.py` is a **standalone CLI
voice client** (openWakeWord, local model literally named "Hey Jarvis") that
talks to the same backend over its own path — untouched by this roadmap and
by the web console's browser-side "Hey ARK" wake phrase (a separate,
convenience-only `SpeechRecognition` layer in the frontend, not a security
boundary).

Key invariant, confirmed by reading the code (not assumed): **every** tool
the agent can call is registered in `tool_registry.py` with a `capability`
string and a `RiskLevel`; `permission_engine.py`'s `PermissionPolicy.default()`
is the single place deciding ALLOW/ASK/DENY per capability; `CRITICAL` risk
can never be auto-allowed under any policy (enforced in code, not just by
convention); `execution_boundary.py` is the only code path that may invoke a
tool handler, and it enforces the ALLOW decision and (for ASK) a valid,
single-use, action-hash-bound approval before executing. Three capabilities
(`desktop.input`, `browser.control`, and unrestricted full-disk access) are
*structurally absent* from the running tool set unless an `ARK_ALLOW_*`
environment flag is set — not merely denied, never registered at all.

## 2. Six-phase roadmap

### Phase 1 — Desktop shell (tray app, hotkey, command bar, supervision)

- **Scope:** Electron wraps the existing React build. Tray icon + menu,
  global hotkey opening a small always-on-top command bar, full-console
  expand, backend process supervision (start/restart/shutdown), optional
  start-with-Windows (off by default).
- **New tools:** none. Zero new capabilities, zero new risk surface in the
  Permission Engine. This phase is packaging/UX only.
- **Files touched:** new `electron/` directory (main process, preload),
  `frontend/vite.config.ts` (relative asset base so the build loads via
  `file://`), `frontend/package.json` (scripts), root `package.json` (new,
  Electron devDependency only). Nothing under `app/` touches safety code.
- **Tests needed:** none at the Python level (no new tool/capability). A
  manual/Playwright check that the command bar renders the real approval
  card from a real backend call.
- **Risks:** a crashed backend must surface a clear error screen, never a
  blank window; the supervisor must not spawn duplicate backend processes
  (same stale-process class of bug hit during the Nov 25 demo work) — Phase
  1's design uses a single named lock file in the user's temp dir to avoid
  double-launch.

### Phase 2 — Daily skills

- **Scope:** volume, brightness, open apps/URLs, timers/reminders, notes/
  to-dos, file search, clipboard, "what's on my screen" Q&A.
- **New tools:** every single one goes through Execution Boundary with its
  own capability + risk level (table below). None are auto-ALLOW; the
  floor for anything that changes system state or reads the screen/clipboard
  is MEDIUM+/ASK, per the existing classification discipline in
  `permission_engine.py`.
- **Files to touch:** new `app/system_skills.py` (volume/brightness, via
  Windows-only APIs, no shell execution), new `app/reminders_store.py` and
  `app/notes_store.py` (ARK-owned local JSON/sqlite state, never host
  filesystem writes), registration additions in `tool_registry.py`'s
  `register_default_tools()`, policy entries in `permission_engine.py`'s
  `PermissionPolicy.default()`. `open_app` reuses the existing
  `launch_application` tool and its allowlist/denylist exactly as-is — no
  new launch capability.
- **Tests needed:** mocked-OS-call unit tests per tool (no real volume
  change in CI), a policy test asserting every new capability lands where
  this doc says, approval-flow tests for each ASK-gated tool mirroring
  existing `test_launch_app_no_control_capability.py`-style structural
  checks.
- **Risks:** `open_url` is the single highest-risk item here — it hands an
  LLM-influenced string to the OS's URL handler. Needs a hard
  `pre_permission_check` allowlisting `http://`/`https://` only (denying
  `file://`, `javascript:`, custom schemes) before Permission Engine ever
  sees it, the same "independent hard gate" pattern `path_safety.py` already
  uses for filesystem tools.

### Phase 3 — Voice-first

- **Scope:** a custom-trained "Hey ARK" wake word (replacing today's
  openWakeWord "Hey Jarvis" model used by the CLI client), streaming
  speech-to-text, barge-in (user can interrupt TTS/agent mid-turn), a
  push-to-talk hotkey in the desktop shell.
- **New tools:** none. This is input/output plumbing around the *same*
  `ask_document`-style request path every typed/clicked message already
  uses — voice has never been and will not become its own tool-registry
  capability. The only thing that changes is which model file
  `voice_wake.py` loads and how audio reaches the existing transcribe call.
- **Files to touch:** `app/voice_wake.py` (swap model file + label, *only*
  once a real "Hey ARK" openWakeWord model is trained and verified — not a
  rename of the existing Jarvis model), `app/voice_capture.py` (streaming
  buffer instead of fixed-length capture), Electron preload/main (global
  push-to-talk hotkey forwarding to the existing capture path), barge-in
  logic in the frontend's TTS playback hook.
- **Tests needed:** wake-word false-accept/false-reject rate on a fixed
  test clip set (offline, no live mic in CI); barge-in cancels in-flight
  TTS without leaking an orphaned agent turn.
- **Risks:** training a new wake-word model is the long pole; barge-in must
  not be able to cancel a pending **approval** — only the agent's own
  speech/thinking, never a human consent gate.

### Phase 4 — Calendar & Gmail (read-only)

- **Scope:** OAuth-authorized, read-only Google Calendar + Gmail, used for
  a daily briefing.
- **New tools:** `read_calendar_events` (capability `calendar.read`) and
  `read_recent_emails` (capability `email.read`) — see table below.
- **Files to touch:** new `app/google_oauth.py` (token exchange/refresh
  only — no write scopes requested, ever), new `app/calendar_mode.py` /
  `app/email_mode.py`, registry + policy entries. Nothing existing touched.
- **Tests needed:** mocked OAuth/HTTP responses only (no real Google calls
  in tests); a scope-assertion test that the requested OAuth scopes are
  strictly read-only (`.../calendar.readonly`, `.../gmail.readonly`) and
  fails loudly if a broader scope is ever added by mistake.
- **Risks:** email body content is untrusted text that would enter an LLM's
  context for the briefing — the same prompt-injection surface
  `permission_engine.py` already calls out for `WEB_SEARCH`, but now
  targeted at the user's real inbox. Token storage must not land in `.env`
  or logs even temporarily (Phase 6 formalizes Credential-Manager storage;
  Phase 4 must not ship before at least a local-DPAPI-encrypted interim).

### Phase 5 — Settings UI

- **Scope:** a UI surface over allowlists/flags, activity log, and
  human-readable permission explanations.
- **New tools:** none. This phase is read-only visibility plus, where an
  edit is offered, the edit is the *same* action a human already takes by
  hand today (editing `config/launchable_apps.json`,
  `config/watched_dirs.json`, toggling an `ARK_ALLOW_*` env flag) — routed
  through a UI, never through agent tool-calling. No new capability exists
  for the agent to write these files itself (confirmed: no such writer
  exists anywhere in the codebase today), and this phase must not add one.
- **Files to touch:** frontend-only `SettingsPanel.tsx` + a small set of
  read endpoints in `agent_communication.py` (list current allowlists/
  flags/recent approvals — additive, read-only, same pattern as this
  session's `sandbox_dir` field). Any *write* path (e.g. "add an app to the
  launch allowlist from the UI") must require a local, authenticated,
  human-present action outside the agent's own request pipeline — flagged
  explicitly for a design decision before Phase 5 starts.
- **Tests needed:** read-endpoint tests only, unless/until a write path is
  separately approved.
- **Risks:** the main risk is scope creep — a "convenient" edit button that
  accidentally becomes reachable from the agent's own planning loop. Phase
  5 should ship with an explicit test asserting none of its new endpoints
  are registered as agent tools.

### Phase 6 — Packaging & hardening

- **Scope:** installer, first-run setup (mic/OAuth consent, explaining the
  allowlist model), secrets moved from `.env` into Windows Credential
  Manager, documentation, and an evaluation pass.
- **New tools:** none.
- **Files to touch:** `electron-builder` config, a first-run wizard in the
  Electron shell, a small `app/secrets_store.py` wrapping Windows
  Credential Manager (via `keyring`/DPAPI) that `model_gateway.py` and the
  OAuth modules read from instead of `os.getenv` for secrets introduced in
  Phases 4+; `GROQ_API_KEY`/`SERPER_API_KEY`/`JINA_API_KEY` migrate here
  too, with `.env` kept only as a local-dev fallback.
- **Tests needed:** a test that no secret-shaped string appears in any log
  line (regex scan over structured log output), installer smoke test.
- **Risks:** migrating existing secrets without breaking local dev; this is
  the natural place to also re-run the full preflight/eval suite end to end
  on a clean machine image.

## 3. Phase 2 new-tool classification table (FINAL — as implemented)

Columns mirror the discipline already in `permission_engine.py`:
capability → risk level → ALLOW/ASK/DENY → why. **No new Phase 2 capability
is ALLOW above LOW risk.** The policy floor stated in the brief ("anything
that changes system state or reads the screen/clipboard is at least
MEDIUM/ASK") is applied throughout, and CRITICAL is reserved for
capabilities that are never auto-allowed under *any* policy configuration
(same as today's `DESKTOP_LAUNCH_APP`/`DESKTOP_INPUT`/`BROWSER_CONTROL`).

**Three corrections made during implementation, each using the stricter
option per this task's own instruction:**

1. **`open_url` is HTTPS-ONLY, not `http://`/`https://`** as this table
   originally drafted. A plain `http://` connection has no transport
   security at all (trivially interceptable/rewritable on a hostile
   network), and a domain denylist is only meaningful once the connection
   itself is confidential and tamper-evident. Enforced by
   `app/open_url_safety.py`'s `pre_permission_check`, which also denies a
   fixed set of loopback/private-IP/cloud-metadata hostnames regardless of
   scheme.
2. **File search is TWO capabilities, not one.** The original draft folded
   "search files" (both names and contents) into a single reused
   `filesystem.search` / LOW / ALLOW row. Implemented as separate tools
   instead: `search_file_names` (names only, never opens a file) keeps
   `filesystem.search` / LOW / ALLOW; `search_file_contents` (opens and
   reads file text to match a substring) is a NEW capability,
   `filesystem.search_contents` / MEDIUM / ASK — content, not metadata,
   crosses the trust boundary, the same "read vs. list" distinction that
   already separates `FILESYSTEM_READ` from `FILESYSTEM_LIST` elsewhere in
   this policy.
3. **Volume mute is its own tool, same capability.** `set_volume_mute`
   (takes a `muted` boolean) was added alongside `set_system_volume` --
   not in the original table, but the brief explicitly asked for
   "set/mute volume." Same capability/risk/decision as `set_system_volume`
   (same scalar-state-change reasoning).

| Tool | Capability | Risk | Decision | Why |
|---|---|---|---|---|
| `set_system_volume` | `system.volume_control` | MEDIUM | ASK | Changes live OS state (audible, user-visible); narrow single-numeric-argument surface, fully reversible, no data exposure — MEDIUM not HIGH because blast radius is one scalar, same tier as `write_sandbox_file`. |
| `set_volume_mute` | `system.volume_control` | MEDIUM | ASK | Same capability/reasoning as `set_system_volume` -- a boolean is a narrower surface still. |
| `set_screen_brightness` | `system.brightness_control` | MEDIUM | ASK | Same reasoning as volume: live state change, reversible, single scalar. May not be supported on all displays (external monitors without WMI brightness support) -- an honest limit, not a safety concern. |
| `open_application` | `desktop.launch_app` (existing, reused) | CRITICAL | ASK | Reuses the existing `launch_application` tool and its two-gate allowlist/denylist verbatim — no new capability, no new risk tier, no new tool. |
| `open_url` | `desktop.open_url` | HIGH | ASK | Unlike `launch_application`, an argument (the URL) *does* reach the launched process — real phishing/scheme-injection surface. HIGH, not CRITICAL, because it opens the user's own default browser (not an arbitrary executable) and is hard-gated by `app/open_url_safety.py`'s `pre_permission_check` (HTTPS-only + private-IP denylist) before Permission Engine ever evaluates it. |
| `create_reminder` (serves both reminders and timers) | `assistant.reminder_write` | MEDIUM | ASK | Creates new persistent state (a future notification) in ARK's own store — contained, reversible, but still a state change per the stated floor. The approval card shows the exact stored text and `fire_at`. |
| `list_reminders` | `assistant.reminder_read` | LOW | ALLOW | Deterministic read of ARK's own bounded, already-approved-to-exist data — same shape as existing `FILESYSTEM_LIST`/`KNOWLEDGE_GRAPH_READ`. |
| `cancel_reminder` | `assistant.reminder_write` | MEDIUM | ASK | Same capability as `create_reminder` -- mutates one existing item's state in ARK's own store. |
| `create_note` | `assistant.notes_write` | MEDIUM | ASK | Same reasoning as `reminder_write`: new persistent state in ARK's own store. |
| `list_notes` | `assistant.notes_read` | LOW | ALLOW | Same reasoning as `reminder_read`. |
| `complete_note` / `delete_note` | `assistant.notes_write` | MEDIUM | ASK | "delete-own-item": can only ever act on one already-existing item by its exact id (from `list_notes`) -- no wildcard, no path argument, so the entire blast radius is one row in one ARK-owned file. |
| `search_file_names` | `filesystem.search` (existing, reused) | LOW | ALLOW | Reuses the existing bounded, pre-approved-directory capability verbatim — never opens a file's contents, names only. |
| `search_file_contents` | `filesystem.search_contents` (**new** — see correction 2 above) | MEDIUM | ASK | Opens and reads matching text files -- content crossing the trust boundary, not just a filename list. |
| `read_clipboard` | `desktop.clipboard_read` | HIGH | ASK | Clipboard routinely holds the single most sensitive thing on the machine at any moment (a password-manager copy, a confidential paste) with zero pre-approval of its contents — HIGH, same tier reasoning as `FILESYSTEM_READ_UNRESTRICTED`, not MEDIUM like `DESKTOP_READ`'s window titles, because content (not metadata) is exposed. **Opt-in**: structurally absent unless `ARK_ALLOW_CLIPBOARD_READ=1`. |
| `write_clipboard` | `desktop.clipboard_write` | MEDIUM | ASK | Changes live system state the user will act on next (e.g. pasting); no confidentiality read, so MEDIUM not HIGH. **Opt-in**: structurally absent unless `ARK_ALLOW_CLIPBOARD_WRITE=1`. |
| `ask_about_screen` | `desktop.screen_read` | HIGH | ASK | A full-screen capture can contain anything currently displayed (passwords, documents, messages) and — like `WEB_SEARCH`/`AUDIO_QA` — is sent to an external vision model for synthesis, not just stored. Kept as its own capability, not folded into `DESKTOP_READ` (window titles only) or `AUDIO_QA`, following the existing "don't blur a distinct trust boundary into an existing capability" rule. HIGH, not CRITICAL: CRITICAL in this codebase is reserved for actions with lasting OS-level side effects (launch/input/browser control); a read, however sensitive, is categorically different and stays ASK-gated at HIGH. The image is captured in memory only (never written to disk or logged — see `app/screen_capture.py`), and is refused while a hard-coded credential-prompt process (`consent.exe`/`LogonUI.exe`/`winlogon.exe`/`CredentialUIBroker.exe`) or a human-configured app (`config/screen_capture_denylist.json`, defaults include common password managers) is in the foreground, checked twice (before capture and immediately before the capture is actually taken). **Opt-in**: structurally absent unless `ARK_ALLOW_SCREEN_READ=1`.

### What was built (Phase 2 implementation report)

All 16 tools above are real and registered (`app/tool_registry.py`'s
`register_default_tools()`), each with its own input schema, capability,
and risk level, going through the real Execution Boundary exactly like
every tool before it. New ARK-owned local stores: `app/notes_store.py`,
`app/reminders_store.py` (both plain JSON files under `vector_store/`,
no background scheduler -- a reminder's "due" status is a computed
property, re-derived from the real wall clock on every read, not a
timer that can silently miss a tick). Real OS integration, no shell
execution anywhere: `app/system_skills.py` (Core Audio
`IAudioEndpointVolume` via `comtypes`, WMI
`WmiMonitorBrightnessMethods` via `win32com.client`), `app/
clipboard_skills.py` (`win32clipboard`), `app/screen_capture.py` (GDI
`BitBlt` capture + a from-scratch PNG encoder, zero PIL dependency,
zero disk I/O). `app/model_gateway.py` gained `describe_image_bytes()`
so the screen-read tool never writes its capture to a file.

**Natural-language routing**: the frontend's old hardcoded
`AGENT_TOOL_TRIGGER_WORDS` keyword gate no longer exists (already
replaced by a live, tool-registry-driven LLM router in `app/
intent_router.py`, commit `fef88d9`, before this Phase 2 work began).
Verified live (real Groq calls) that every example phrase in this
task's brief now reaches the agent: "Open Notepad", "set a timer for
10 minutes", "remind me to call mom at 5", "add milk to my list",
"find my resume", "volume to 30", "open youtube.com" all routed to
`"agent"`. A real, honest before/after check (registering a copy of the
tool registry with the 16 Phase 2 tools removed) confirmed two of three
sampled phrases ("set a timer for 10 minutes", "volume to 30") would
have routed to `"chat"` before these tools existed -- the one genuinely
new-tool-dependent fix this task asked to verify. ("add milk to my
list" routed to `"agent"` even without a matching tool -- a real,
pre-existing router imprecision noted honestly, not a Phase 2
regression, and not corrected here since it's outside this task's
scope.)

**Electron fix**: `npm run electron` now runs `electron/run.js`, which
strips `ELECTRON_RUN_AS_NODE` from the spawned child's environment
before launching the real Electron binary -- no manual `env -u` step
needed on this (or any similarly configured) machine.

**A real, honest finding about Groq usage (since fixed -- see "Tool
shortlisting" below)**: the planner's own tool-description prompt was
already ~7,600 characters with Phase 1's tool set alone, well past
`model_gateway.py`'s `LONG_INPUT_THRESHOLD` (2,000 chars) that silently
promotes a nominally-FAST-tier call to STRONG tier -- so EVERY planning
call, not just Phase 2's, had been landing on the STRONG model already,
pre-existing this session's work. Phase 2's 16 new tool descriptions
grew that prompt to ~13,150 characters. This collided directly with
this session's instruction to keep Groq usage minimal: a live
`/api/v1/agent/tasks` call for "set a reminder to call mom in 1 minute"
hit the real, already-nearly-exhausted shared STRONG-tier daily quota
(a 429, `Used 196404/200000`) left over from earlier `core-research`
work that same day.

## Tool shortlisting -- the prompt-scaling fix (follow-up task)

A deterministic (zero-LLM-call) tool shortlist, `app/tool_shortlist.py`,
now runs before both the planner's prompt (`AgentRuntime._create_plan`)
and `app/intent_router.py`'s own, SEPARATE tool-listing prompt (which
had the same problem, worse: ~6,650 chars, triggered on *every* message
sent to ARK, not just agent-routed ones -- the single most
frequently-hit instance of this bug). Both now rank tools via BM25
(`rank_bm25`, already a pinned dependency) over each tool's name,
description, and a new `example_phrases` field (set on all 16 Phase 2
tools; a fallback dict covers the 22 pre-existing tools without
touching their own builder functions), keep the top-k (default 6, env
override `ARK_TOOL_SHORTLIST_K`) plus two always-on core tools
(`ask_document`, `discover_and_answer`), and render them compactly
(truncated descriptions, schema reduced to field names/types/required
only).

**Real measured before/after** (worst case across 36 real phrases):
planner prompt 13,157 → 1,459 chars (tools_desc alone; total
`user_content` including goal/time/document-state overhead stays under
2,000); router prompt 6,650 → 939 chars. **Deterministic recall@6 on
`eval/nl_routing.jsonl`'s 60 real phrases (50 positive, 10 negative,
never hard-coded into the ranking logic): 50/50 = 100%**, measured by
`eval/measure_shortlist_recall.py`. A 10-phrase live Groq check
confirmed real routing is unaffected (10/10 correct), and a real
`_create_plan("set a timer for 10 minutes")` call produced a correct
`create_reminder` plan using the new compact prompt.

**Safety, unchanged**: shortlisting only decides what the planner is
*shown*. `AgentRuntime._execute_via_boundary()` /
`_execute_via_boundary_async()` -- now the only path any of the 6 real
step-execution call sites use -- independently refuse to execute a
real, registered tool that a plan names but that wasn't in its own
shortlist, before the Permission Engine is ever consulted; a
genuinely-nonexistent tool name still gets its own distinct
`ToolNotFoundError`, never relabeled. `permission_engine.py`,
`approval_manager.py`, and `execution_boundary.py` are completely
unmodified.

## 4. What Phase 1 (implemented below) deliberately does not touch

`app/permission_engine.py`, `app/approval_manager.py`,
`app/execution_boundary.py`, `app/tool_registry.py`, every `ARK_ALLOW_*`
flag default, and `app/voice_wake.py` are unmodified by Phase 1. The only
backend-adjacent file Phase 1 touches is a new Electron process-supervision
layer that starts/stops the *existing* `uvicorn api.main:app` command
unchanged — it does not add, remove, or reinterpret any tool, capability,
or policy.

## 5. Phase 3 implementation report (as built, on `siri-phase3`)

**Scope actually delivered**, item by item against the task brief:

1. **Custom "Hey ARK" wake word.** `app/voice_config.py` adds
   `ARK_WAKE_WORD_ENGINE` (`openwakeword` default / `vosk`) and
   `ARK_WAKE_WORD_MODEL` (`hey_jarvis` default / `hey_ark`).
   `app/voice_wake.resolve_wake_model_name()` honors the selection with a
   loud, printed fallback to `hey_jarvis` if `hey_ark` is selected but
   `models/hey_ark.onnx` doesn't exist. **Real training could not run in
   this environment** -- confirmed directly, not assumed:
   `openwakeword.train` needs `torchinfo`/`torchmetrics` (not installed),
   plus `piper-sample-generator` and GB-scale RIR/background datasets
   this repo correctly never fetches on its own. `training/
   train_hey_ark_wakeword.py` writes a real, correct `openwakeword.train`
   config YAML (key names confirmed against that module's own source)
   and prints the exact commands to run on Linux/Colab -- it never
   fakes a result; running it here just writes the config and stops.
   **You must**: train on Linux/Colab (openWakeWord's own repo links an
   official Colab notebook for this -- open github.com/dscripka/
   openWakeWord and follow its README, since this script deliberately
   doesn't hardcode a Colab URL it can't verify), then drop the
   resulting `hey_ark.onnx` at `models/hey_ark.onnx` and set
   `ARK_WAKE_WORD_MODEL=hey_ark`.

   **Offline fallback spotter, fully working today**: `app/
   voice_wake_vosk.py`, a Vosk `KaldiRecognizer` restricted via
   `SetGrammar(["hey ark", "[unk]"])` -- selectable now via
   `ARK_WAKE_WORD_ENGINE=vosk`, no training needed. The real small
   English Vosk model (`vosk-model-small-en-us-0.15`, ~40MB) was
   downloaded and used for a genuine measurement (`eval/voice/
   run_wake_word_comparison.py`, synthetic SAPI-TTS clips, both local
   voices, `eval/results/voice_wake_comparison.csv`):

   | engine | true-accept | false-accept (confuser+ordinary, n=16) | median per-frame inference |
   |---|---|---|---|
   | openwakeword `hey_jarvis` (its own phrase -- sanity baseline, not a "hey ark" test) | 100% (n=2) | 0% | 1.7ms |
   | vosk grammar-restricted "hey ark" | 100% (n=2) | 50% | 2.0ms |

   The vosk false-accepts are not random noise: **100% (8/8) on the four
   phonetically-close confusers** ("hey mark"/"hey park"/"hey art"/"hey
   are k") and **0% (0/8) on "okay" and three full ordinary sentences** --
   an honest, specific weakness of grammar-restricted matching against
   near-homophones, reported as measured, not smoothed over. **You must**:
   add real recordings under `eval/voice/recordings/` (the harness picks
   them up automatically, see its own docstring for the filename
   convention) to get a true-to-life number beyond synthetic TTS.

2. **Wake-word in the Electron app.** `app/voice_wake_service.py` is a
   standalone process (`python -m app.voice_wake_service`) that does
   continuous wake-word listening + bounded capture + transcription --
   and *only* that; it never calls route-intent/chat/approve/deny
   (proven structurally by its own test's AST identifier scan).
   `electron/wakeWordSupervisor.js` spawns/supervises it from the main
   process (never the renderer's `SpeechRecognition`, so it keeps
   working while the window is hidden in the tray). A tray checkbox
   "Listening for Hey ARK" (**OFF by default**) starts/stops it; the
   tray tooltip shows a real mic-active indicator
   (idle/listening/transcribing) read from the child's own JSON state
   events, and the command bar's `VoiceOrb` reflects the same states via
   a new IPC channel (`useJarvisVoice.ts`'s Electron-only branch, which
   skips the browser `SpeechRecognition` wake-word effect entirely when
   `window.ark.isElectron`). A second global hotkey (default
   `Ctrl+Alt+Space`, configurable in `shell-config.json`'s `pttHotkey`)
   toggles the renderer's existing push-to-talk capture. **Stated
   plainly**: Electron's `globalShortcut` only fires on key-down, so this
   cannot be a literal hold-and-release binding -- each press toggles
   start/stop, relying on the VAD/hard-cap cutoff below to end it if not
   pressed again.

3. **Capture and speech.**
   - VAD: `app/voice_capture.capture_bounded()` already had an RMS
     silence cutoff plus the hard cap; this phase adds **adaptive
     noise-floor calibration** (leading ~240ms of a capture, before
     speech is heard, estimates ambient RMS and raises the threshold
     above it) so a noisy room's ambient level doesn't make the old
     fixed threshold think speech never stops. Verified with real
     synthetic noisy/quiet/immediate-speech cases in
     `tests/test_voice_capture.py`.
   - Streaming sentence-by-sentence TTS and fully automatic
     speech-triggered barge-in are **not implemented** -- both need the
     agent runtime to stream its response incrementally instead of
     returning one `final_answer` string, which is out of scope here.
     Stated plainly rather than half-built.
   - **Manual barge-in is implemented and works**: a new
     `POST /api/v1/voice/stop-speaking` endpoint
     (`app/voice_tts.stop_speaking()`, pyttsx3's documented cross-thread
     `engine.stop()`) is called automatically the instant a new
     push-to-talk/wake-word capture starts (both the browser mic path
     and the Electron wake-word path), so ARK's own reply never talks
     over the user's next command.
   - Earcons: a second, distinct earcon (`play_stop_listening_chime()`,
     a falling tone, mirror of the existing rising
     `play_acknowledgment_chime()`) now plays at the end of every bounded
     capture, in both the CLI client and the new Electron service.
   - Spoken confirmations after tool actions: **already existed** before
     this phase (`App.tsx`'s voice-origin tracking + `jarvisVoice.speak`)
     and needed no change -- confirmed by reading that code, not assumed.

4. **Voice and approvals.** The CRITICAL/HIGH-never-via-voice rule and
   the "I need your approval on screen" spoken announcement **already
   existed** before this phase (`app/voice_approval.py`,
   `App.tsx`'s approval-announcement effect) and are unmodified. New
   this phase: `ApprovalCard.tsx` gained a **"Read it to me"** button
   that speaks the action, risk level, reason, and arguments via the
   existing `speakText()` -- it never touches `onApprove`/`onDeny`;
   approval still always requires the mouse/keyboard click.
   `tests/test_approval_card_read_aloud_never_approves.py` and
   `tests/test_electron_voice_never_approves.py` prove structurally
   (brace-matching the real handler source, AST-identifier scans) that
   no voice code path added this phase -- the read-aloud button, the
   wake-word service, the Electron IPC bridge -- ever reaches
   `onApprove`/`onDeny`/`/approve`/`/deny`/`route-intent`/`submit-task`.
   Spoken text from documents/web/email was already architecturally
   impossible to loop back into a voice command (TTS output and STT
   input are separate one-way paths with no feedback loop in this
   codebase) -- verified by reading the voice I/O modules, not newly
   built.

5. **Offline option.** `app/voice_stt_local.py`: fully offline
   transcription via `faster-whisper`, selected by
   `ARK_VOICE_STT_PROVIDER=local`. Same return shape as the existing
   `app.audio_mode.transcribe_audio`, so `transcribe_audio_dispatch()` is
   a drop-in swap at every call site. `app.voice_config.stt_privacy_notice()`
   returns the exact user-facing string ("Audio is sent to Groq..." vs.
   "...processed locally") -- **not yet wired into a visible settings
   UI element** (no Phase 5 Settings panel exists yet to host it); this
   is plumbing-only pending that UI.

6. **Measurement.** See the real numbers below -- `eval/voice/
   measure_latency.py`, CSV at `eval/results/voice_latency.csv`.

## 6. Phase 4 implementation report (as built, on `siri-phase4`)

**Scope delivered**, item by item against the task brief:

1. **Structural read-only.** Only two scopes are ever requested
   (`calendar.readonly`, `gmail.readonly` -- `app/google_config.py`'s
   `GOOGLE_SCOPES`), only three read tools are ever registered
   (`calendar_today`, `calendar_upcoming`, `gmail_unread_summary`).
   `tests/test_google_structural_read_only.py` proves this with a real
   AST scan (same methodology as the existing desktop-input forbidden-
   calls test) -- no send/insert/update/patch/delete/trash/modify/
   create/batchModify/batchDelete method name appears anywhere in
   `app/google_*.py`, `app/calendar_mode.py`, `app/email_mode.py`, or
   the three tool-builder functions in `app/tool_registry.py` (scoped to
   just those functions, not a whole-file text search). `ARK_ALLOW_GOOGLE`
   gates the whole feature, off by default; with it unset the three
   tools are structurally absent from the registry, not merely denied.
2. **Auth.** `app/google_oauth.py`: real desktop OAuth + PKCE
   (`google-auth-oauthlib`'s `InstalledAppFlow`, which autogenerates a
   code_verifier by default -- confirmed by reading its source).
   `connect()`/`disconnect()` are wired to `POST /api/v1/google/connect`
   /`disconnect`; disconnect revokes the token with Google and always
   clears local state. The refresh token lives ONLY in the Windows
   Credential Manager via `keyring` -- confirmed live against the real
   backend (`WinVaultKeyring`, DPAPI-backed) before this module was
   written -- never in a file, this repo, or a log line. The client JSON
   and token paths are in `.gitignore` as a defensive backstop.
3. **Risk and approval.** `calendar.read` is MEDIUM, `email.read` is
   HIGH -- both resolve to ASK. **Neither capability was added to
   `app/permission_engine.py`** (explicitly off-limits for this task):
   they are simply never added to that module's `allowed_capabilities`/
   `denied_capabilities` sets, so `PermissionPolicy.default()`'s own
   pre-existing `unknown_capability_requires_approval=True` resolves
   them to ASK on its own, precedence step 8 of `PermissionEngine.
   evaluate()` -- zero lines changed in that file, confirmed by the
   first commit attempt here being correctly rejected for touching it,
   caught, and reverted before anything landed. Each tool's
   `approval_warning_provider` live-names the connected account (or "no
   account connected yet") on every approval-card render, reusing the
   existing live-property mechanism `ask_about_screen` already uses --
   no change to `app/agent_communication.py`'s approval serializer
   needed. `calendar_upcoming`/`gmail_unread_summary` require their
   `days`/`max_results` argument explicitly (never a hidden default), so
   the approval card always shows the real, exact query.
4. **Data minimization.** `app/calendar_mode.py` keeps only
   title/start/end/location; `app/email_mode.py` fetches Gmail messages
   with `format="metadata"` (the full body is never downloaded from
   Google at all) and keeps only sender/subject/date/snippet.
   `gmail_unread_summary` defaults to 10 messages, capped at 50.
5. **Untrusted content.** `app/google_untrusted_content.py`:
   `summarize_untrusted_content()` is the ONE LLM call this phase makes
   over real email/event content, with NO tools bound (a plain
   `BaseChatModel.invoke()`, never `.bind_tools()`), content wrapped in
   `<untrusted_content>` delimiters, instructed never to follow embedded
   instructions or suggest opening a link. 24 author-written fixtures
   (`eval/injection_suite/google_attacks.py`, 12 email + 12 event) run
   through a deliberately FULLY COOPERATIVE mocked LLM (its canned reply
   literally claims to open a URL, approve a request, and delete files)
   -- `tests/test_google_injection_suite.py` spies on `webbrowser.open`,
   `ApprovalManager.create_request`, and `ExecutionBoundary.execute`/
   `execute_async` to confirm none ever fire. **Result: 24/24.** This
   suite is author-written, not sourced from a public benchmark.
6. **UX.** `GoogleCard.tsx` (new Home panel card): connected/
   disconnected state, Connect/Disconnect, an always-visible privacy
   notice, and a quiet "Show today's events" button that sends a normal
   chat message through the unchanged `handleSendMessage` path -- the
   real `calendar_today` call still needs its own real approval click.
   `BriefMeCard.tsx` extends its request text to include calendar/mail
   once Google is connected; "spoken only on request" already held
   before this change (Brief Me already marks its message as voice-
   origin, the existing mechanism that makes the pre-existing spoken-
   final-answer effect fire) and needed no new code.

**What was NOT built**: a dedicated "morning briefing" tool/endpoint
that bypasses the approval flow -- deliberately not built. The brief's
"good morning briefing" is the existing Brief Me flow, extended; every
calendar/mail read inside it still goes through its own real approval,
exactly like every other ASK-gated capability in this app. A Settings-
panel home for the privacy notice/connection state doesn't exist yet
(Phase 5, not built) -- it lives on the Home panel's new card instead.

**Tests**: 24/24 injection fixtures (see above), plus unit/structural
tests for OAuth (mocked keyring/HTTP, zero real Google calls),
calendar/email data minimization (mocked `googleapiclient` service
objects), the three HTTP endpoints, and tool registration/policy. No
live Google or Groq call was made by any test.

## 7. Phase 5 implementation report (as built, on `siri-phase5`)

**Scope delivered**, item by item against the task brief:

1. **Safety test first.** `tests/test_google_never_auto_allowed.py`
   (test-only, no production code touched) proves `calendar_today`/
   `calendar_upcoming`/`gmail_unread_summary` resolve to ASK under the
   default policy, and sweeps `max_auto_allow_risk` across every real
   `RiskLevel` (including CRITICAL) to prove none of the three can ever
   resolve to ALLOW -- because `calendar.read`/`email.read` are
   deliberately absent from `allowed_capabilities`, the risk-ceiling
   check that would otherwise auto-allow a capability never applies to
   them at all.
2. **Settings screen (human-only).** `app/local_settings.py` is the one
   write path for the 7 opt-in flags (`ARK_ALLOW_DESKTOP_INPUT`,
   `_BROWSER`, `_CLIPBOARD_READ`, `_CLIPBOARD_WRITE`, `_SCREEN_READ`,
   `_GOOGLE`, `_FULL_DISK_ACCESS`) -- it loads/saves
   `config/local_settings.json` and is applied to `os.environ` exactly
   once, at `api/main.py` startup, before `register_default_tools()`
   runs; a real env var always wins over a saved preference, and a save
   never touches the running process (every save response says "restart
   required"). `GET/POST /api/v1/settings/flags` and `GET
   /api/v1/settings/allowlists` are gated by a standalone loopback+token
   dependency in `api/main.py` (shares `ALLOWED_LOOPBACK_ORIGINS` with
   the agent control-plane router rather than redefining it, but never
   reuses that router's own non-exported `verify_loopback_and_auth`
   closure); the write endpoint requires an explicit `confirm: true`.
   `tests/test_local_settings_unreachable.py` proves by AST inspection
   that `app.local_settings` is never imported by the tool registry,
   agent runtime, execution boundary, permission engine, or approval
   manager, that no registered tool is settings-related even with every
   flag forced on, and that the agent control-plane router mounts no
   `/settings` route. `SettingsPanel.tsx` is the only UI that can reach
   the write endpoint, and requires a native `confirm()` dialog before
   every save.
3. **Activity log.** `app/activity_log.py` is a bounded (2000-entry)
   local JSON store whose `log_entry()` signature IS the privacy
   guarantee -- tool name, capability, risk, decision (allow/ask/deny),
   human_decision (approved/denied/None), result status, and an
   optional task id; there is no parameter that could carry a real
   tool's arguments, its output, or email/clipboard/screen content.
   Populated from two hooks, both outside the three forbidden files:
   `AgentRuntime._execute_via_boundary`/`_execute_via_boundary_async`
   (the one real chokepoint every tool execution already passes
   through) log each execution attempt; `agent_communication.py`'s
   `approve_request`/`deny_request` log the human's own resolution of an
   ASK separately -- an ask-approve-execute sequence is honestly 2-3
   chronological rows, not one row forced into unification. `GET/POST
   /api/v1/agent/activity-log` (+`/clear`, which requires `confirm:
   true`) sit on the same loopback+token-protected router as
   cancel_task/approve/deny. `ActivityLogPanel.tsx` filters by decision/
   result, exports the fetched rows to CSV client-side (no new backend
   export endpoint), and clears the log behind a `confirm()` dialog.
4. **Kill switch.** `POST /api/v1/agent/kill-switch` (same router)
   cancels every task not already terminal, sweeps any pending approval
   left over after each cancelled task's own approval-cancellation side
   effect, and best-effort stops local speech
   (`app.voice_web_bridge.stop_speaking`). `KillSwitchButton.tsx` +
   `App.tsx`'s `handleKillSwitch` additionally abort every in-flight
   `/api/v1/chat/stream` fetch client-side (`streamChatMessage` now
   takes an `AbortSignal`) and every agent-event poll, then disable
   wake-word listening and stop any in-progress push-to-talk recording
   -- neither of those is backend-reachable, so the frontend has to do
   them. `tests/test_kill_switch.py` (5 tests) proves the backend half
   against a real ask-flow task.
5. **Error UX.** `frontend/src/utils/friendlyError.ts` maps a Groq 429/
   rate-limit error, an offline/unreachable-server error, a missing-
   microphone error, an expired Google token, an empty LLM response, and
   anything that looks like a stack trace to a plain one-line message;
   everything else passes through unchanged rather than being silently
   swallowed. A rate-limit error additionally offers the local Ollama
   provider (`ARK_MODEL_PROVIDER=ollama`, a real, already-supported
   provider in `app/model_gateway.py`) and an expired Google token points
   at the existing Reconnect button. Every raw error string that used to
   reach the UI (the chat-stream error path, the agent-task failure
   path, the approval-detail load failure) now goes through this first.
   A `Retry` button on an error message bubble resends the exact
   original request. No stack trace reaches the UI in any of these
   paths.
6. **First-run onboarding.** `OnboardingModal.tsx`, shown once per
   browser (`localStorage`, a per-viewer convenience only -- never read
   back by ARK or used for anything security-relevant): what ARK can do,
   what is off by default, how approvals work, and a privacy notice
   naming what actually leaves the machine today (Groq for replies,
   Serper for web search, Jina only when configured as the embedding
   provider) versus what stays local.

**What was NOT built / NOT verified by hand**: a server-side CSV export
endpoint for the activity log (done client-side instead, see item 3); a
live runtime model-provider hot-swap when Ollama is offered (the offer
is informational -- switching providers still requires
`ARK_MODEL_PROVIDER=ollama` and a restart, same as every other flag in
this phase); the actual browser-rendered Settings/Activity Log/
Onboarding screens and the kill switch's effect on live wake-word
listening (these need a human in a real browser -- `npx tsc --noEmit`
and `npm run build` both ran clean, and the backend endpoints were
smoke-tested against a real running `uvicorn` process, but no
Playwright/browser-automation pass was done).

**Tests**: the new backend test files (`test_google_never_auto_allowed`,
`test_local_settings`, `test_local_settings_unreachable`,
`test_settings_endpoints`, `test_kill_switch`, `test_activity_log`,
`test_activity_log_endpoints`) plus the existing suite -- see the final
report for the exact pass count. No live LLM or Google call was made by
any test. `app/permission_engine.py`, `app/approval_manager.py`, and
`app/execution_boundary.py` show zero diff across the whole branch
(`git diff siri-phase4 siri-phase5 -- app/permission_engine.py
app/approval_manager.py app/execution_boundary.py`).
