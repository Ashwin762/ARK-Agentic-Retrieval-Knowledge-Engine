"""
Launches one specific, pre-approved application on Windows -- ARK's
first real OS-level ACTION capability, not a read. Deliberately narrow:
starts a process and reports a best-effort confirmation that it started;
does nothing else.

Isolated from the rest of ARK, same posture as app/audio_mode.py's own
module docstring: nothing here is imported by retriever.py, doc_mode.py,
knowledge_graph.py, or evaluator.py.

Structural boundary this module is designed to prove (see tests/
test_launch_app_no_control_capability.py's AST-based static proof):
  - No control input: SetForegroundWindow, PostMessage, SendMessage,
    keybd_event, SendInput, mouse_event are never referenced.
  - No process control beyond the initial launch: TerminateProcess,
    WaitForSingleObject, WaitForMultipleObjects are never referenced --
    once launched, this module has no further opinion about the process.
  - No shell/argument surface: `subprocess` is never imported (avoids
    shell=True / argument-list ambiguity entirely); the only string that
    ever reaches CreateProcess as a command line is the allowlist's own
    `path` field, never anything built from `app_id` via concatenation,
    f-string, or %/`.format()`.
  - Handles are never retained: hProcess/hThread are closed before this
    function returns, and never assigned to any name outside this
    function's local scope.

Two independent gates before a launch is even attempted, in order:
  1. app.launchable_apps_config.get_launchable_app(app_id) -- the
     human-edited allowlist. Unknown app_id -> refused.
  2. app.desktop_launch_safety.is_executable_hard_denied(path) -- the
     hard, non-configurable LOLBins floor. Checked here too, not only as
     the tool's pre_permission_check wrapper (see app.tool_registry's
     build_launch_application_tool() docstring for that layer) --
     deliberate duplication for this specific capability, a documented
     departure from app.audio_mode.py/app.path_safety.py's usual "check
     once, in the tool wrapper only" pattern, because this capability's
     stakes (a real OS process, not a read) justify a caller that never
     depends solely on being invoked through the tool-registry path.

Real, live-tested finding this module's contract accounts for: modern
Windows "packaged" inbox apps (confirmed: notepad.exe on this machine)
can act as a launcher stub that hands off to a differently-PID'd real
process and exits almost immediately -- CreateProcess's own returned PID
is therefore NOT a reliable long-term handle on "the window the user
sees" for every app. This module does not attempt to chase that down
(doing so would mean tracking process trees, a real step toward
"observe/control what got launched" that this slice deliberately
excludes) -- it reports the PID CreateProcess returned and an immediate
STILL_ACTIVE check, honestly labeled as best-effort, then forgets the
process entirely.
"""


def launch_application(app_id: str) -> dict:
    """
    Launches the application registered under `app_id` in
    config/launchable_apps.json.

    Returns on success:
        {"success": True, "app_id": str, "label": str, "path": str,
         "pid": int, "still_running_immediately_after_launch": bool}
    Returns on failure (unknown app_id, hard-denied executable identity,
    or a real launch error):
        {"success": False, "error": "<clear message>"}
    Never raises.
    """
    from app.launchable_apps_config import get_launchable_app

    if not isinstance(app_id, str) or not app_id.strip():
        return {"success": False, "error": "app_id is required and must be a non-empty string."}

    entry = get_launchable_app(app_id)
    if entry is None:
        return {
            "success": False,
            "error": f"'{app_id}' is not a currently-approved launchable app. "
                     f"See config/launchable_apps.json for the real, human-curated list.",
        }
    return _launch_entry(entry)


def launch_known_application(app_id: str) -> dict:
    """
    Launches one app from the known-app allowlist (config/known_apps.json,
    app.known_apps_config) -- the LOW-risk launch_known_application tool.
    Same contract and the same gates as launch_application(): allowlist
    lookup by id (never a path), then the hard denylist, then a launch with
    no arguments. Never raises.
    """
    from app.known_apps_config import get_known_app

    if not isinstance(app_id, str) or not app_id.strip():
        return {"success": False, "error": "app_id is required and must be a non-empty string."}

    entry = get_known_app(app_id)
    if entry is None:
        return {
            "success": False,
            "error": f"'{app_id}' is not on the known-app list. See config/known_apps.json.",
        }
    return _launch_entry(entry)


def _launch_entry(entry: dict) -> dict:
    """Hard-denylist check, then CreateProcess with the allowlist entry's own
    path as the whole command line (quoted, so a path under 'Program Files'
    can't be misparsed), no arguments, handles closed before returning."""
    from app.desktop_launch_safety import is_executable_hard_denied

    hard_denied, reason = is_executable_hard_denied(entry["path"])
    if hard_denied:
        return {"success": False, "error": f"Refused to launch '{entry['id']}': {reason}"}

    try:
        import win32process
        import win32con

        startup_info = win32process.STARTUPINFO()
        handle_info = win32process.CreateProcess(
            None,                       # lpApplicationName -- parsed from lpCommandLine below
            '"' + entry["path"] + '"',  # lpCommandLine -- the allowlist's own path, nothing else
            None, None,                 # process/thread security attributes
            False,                      # bInheritHandles
            win32con.NORMAL_PRIORITY_CLASS,
            None,                       # environment -- inherit
            None,                       # current directory -- inherit
            startup_info,
        )
        hProcess, hThread, pid, _tid = handle_info
        try:
            exit_code = win32process.GetExitCodeProcess(hProcess)
            still_running = exit_code == win32con.STILL_ACTIVE
        finally:
            hProcess.Close()
            hThread.Close()

        return {
            "success": True,
            "app_id": entry["id"],
            "label": entry["label"],
            "path": entry["path"],
            "pid": pid,
            "still_running_immediately_after_launch": still_running,
            "message": f"Opened {entry['label']}.",
        }
    except Exception as e:
        return {"success": False, "error": f"Failed to launch '{entry['id']}' -- {type(e).__name__}: {e}"}
