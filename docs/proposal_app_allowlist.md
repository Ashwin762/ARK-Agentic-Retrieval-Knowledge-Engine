# Proposal: known-app allowlist for voice ("open notepad" without a card)

**Status:** proposal only. Nothing in this branch changes a risk tier or the
permission policy. You decide.

## Problem

"Open notepad" is the most natural voice command, and today it always stops
at a CRITICAL approval. The assistant correctly says "Please confirm on
screen", because voice can never approve HIGH/CRITICAL. That makes the most
common voice action hands-on every time.

## How it works today (read from the code)

| Piece | Where | Today |
|---|---|---|
| Tool | `app/tool_registry.py` → `build_launch_application_tool()` | `launch_application`, capability `Capabilities.DESKTOP_LAUNCH_APP`, **risk CRITICAL** |
| Policy | `app/permission_engine.py` → `PermissionPolicy.default()` | `DESKTOP_LAUNCH_APP` is in `approval_required_capabilities`, so it is always ASK. `max_auto_allow_risk=LOW`. |
| CRITICAL floor | `app/permission_engine.py` → `PermissionEngine.evaluate()` step 3 | Any CRITICAL tool is forced to ASK under every policy. |
| App allowlist | `config/launchable_apps.json` via `app/launchable_apps_config.py` | Edited by hand only; nothing in the code writes it. Today: notepad, calculator. |
| Hard denylist | `app/desktop_launch_safety.py` | cmd, powershell, wscript, rundll32 and other built-in Windows binaries attackers misuse, refused even if allowlisted. |
| Voice consent | `app/voice_approval.py` → `VOICE_SPOKEN_CONSENT_RISK_LEVELS` | `{"low", "medium"}` only |

**Key constraint:** risk is set per tool, not per argument. The engine
evaluates `ToolDefinition.risk_level` and never looks at `app_id`. So
"notepad is LOW, anything else stays HIGH" can't be done inside the existing
tool. It needs a **second tool**.

## Proposal

Add a narrow tool `launch_known_application`:

- **Closed app_id set:** `notepad`, `code`, `chrome`, `explorer`, fixed in the
  code (or in a separate human-edited `config/known_apps.json`). It is never
  the general allowlist, and never a path from the planner.
- **New capability** `Capabilities.DESKTOP_LAUNCH_KNOWN_APP`, **risk LOW**.
- **Same safety gates:** reuses `app.launch_app.launch_application()`
  unchanged, so the hard denylist and the "no arguments, no control after
  launch" design still apply. It takes no command-line arguments, which
  rules out `code C:\secret` or `chrome evil.example`.
- The existing `launch_application` stays exactly as it is (**CRITICAL**,
  always a card) for every other app. Today it is CRITICAL, not HIGH. This
  proposal does not lower it.

Then choose **one** policy option:

| Option | Policy change | What a voice user gets |
|---|---|---|
| **A (recommended)** | Put `DESKTOP_LAUNCH_KNOWN_APP` in `approval_required_capabilities` | Still an ASK, but LOW, so a spoken "yes" works. Every launch still gets a recorded approval. |
| B | Put it in `allowed_capabilities` | No prompt at all: LOW is within `max_auto_allow_risk=LOW`, so it is auto-allowed. It still appears in the activity log. |

## Files that would change

| File | Change |
|---|---|
| `app/tool_registry.py` | Add `Capabilities.DESKTOP_LAUNCH_KNOWN_APP`, `build_launch_known_application_tool()`, and register it in `register_default_tools()`. |
| `app/permission_engine.py` | **Protected file.** Add the capability to the default policy (option A or B), plus its docstring rationale. |
| `config/known_apps.json` (new) | Only if you want the set editable by hand: the ids and paths for notepad, code, chrome, explorer. |
| `app/launchable_apps_config.py` | Add a loader for the known-apps set, read-only, same validation as today. |
| `app/tool_shortlist.py` / `app/intent_router.py` | Make sure "open notepad" plans the known-app tool first. |
| `tests/test_launch_known_app.py` (new) | Closed set, no arguments, hard denylist still enforced, unknown id refused. Policy decision LOW→ASK (A) or ALLOW (B). `launch_application` is still CRITICAL. |
| `tests/test_permission_engine*.py` | A policy snapshot test for the new capability. |

**Unchanged:** `app/approval_manager.py`, `app/execution_boundary.py`,
`app/voice_approval.py`, `app/launch_app.py`, `config/launchable_apps.json`,
and all of `ark/assistant/`. The assistant automatically accepts a spoken
"yes" for LOW.

## Risks to weigh

- **Paths are per user.** `code` lives under
  `%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe` and `chrome` under
  `Program Files`, so the paths must be resolved and checked, not guessed.
- **Explorer and Chrome can browse to anything.** Launching them with no
  arguments is harmless, but they are broader than Notepad. You could start
  with notepad and calculator only.
- **Option B removes the human in the loop** for those launches entirely.
- **Voice false triggers.** With the wake word on, a misheard "open chrome"
  under option B would just happen. Under option A it waits for a "yes".
