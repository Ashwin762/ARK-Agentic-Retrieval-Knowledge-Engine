"""
"What's on my screen" Q&A -- Phase 2 "daily skills" (see
docs/SIRI_ROADMAP.md). Captures the real screen in memory
(app.screen_capture, no disk I/O at any point) and asks the vision
model about it (app.model_gateway.describe_image_bytes), returning
only the text answer -- the image bytes are a local variable in
ask_about_screen() below and go out of scope (nothing retains, caches,
or logs them) the moment this function returns.

Two independent checks run BEFORE any capture is attempted, and ALSO
again right before the capture (foreground app can change between
request and execution -- the same "re-check right before acting"
discipline app.desktop_input.py's _revalidate_target() already uses):
  1. A HARD, non-configurable floor: never capture while a real
     Windows credential-prompt process is in the foreground (consent.exe
     UAC, LogonUI.exe lock/login screen, winlogon.exe, CredentialUIBroker.exe).
  2. A human-configurable second layer (config/screen_capture_denylist.json
     via app.screen_capture_denylist_config) for anything else a human
     never wants captured (password managers, by default).

This module itself never decides whether the tool may run at all --
that's app.tool_registry.register_default_tools()'s ARK_ALLOW_SCREEN_READ
gate (structurally absent/unregistered when unset) and the Permission
Engine's own ASK gate on top of that. This module is what runs AFTER
both of those have already said yes.
"""

import os

# Hard floor -- cannot be removed by editing config/screen_capture_denylist.json.
# Real Windows process names for credential/consent/login UI surfaces.
_HARD_DENIED_PROCESSES = {
    "consent.exe",        # UAC elevation prompt
    "logonui.exe",         # lock screen / login screen
    "winlogon.exe",
    "credentialuibroker.exe",
}

MAX_QUESTION_LENGTH = 500

# Opt-in local vision provider for screen reads specifically -- independent
# of ARK_MODEL_PROVIDER (the GLOBAL chat/planning provider switch). Someone
# may run everything else on Groq but still want screen captures routed to
# a local Ollama model for privacy, so this is its own, narrower setting.
VISION_PROVIDER_ENV_VAR = "ARK_SCREEN_READ_VISION_PROVIDER"
LOCAL_VISION_PROVIDER_NAME = "ollama"


def _configured_vision_provider_name() -> str:
    return (os.getenv(VISION_PROVIDER_ENV_VAR) or "").strip().lower()


def uses_local_vision_provider() -> bool:
    """True if screen reads are configured to use the local Ollama vision model instead of the default external provider."""
    return _configured_vision_provider_name() == LOCAL_VISION_PROVIDER_NAME


def screen_read_privacy_notice() -> str:
    """
    The exact text the approval card shows for ask_about_screen (wired via
    app.tool_registry.build_ask_about_screen_tool's approval_warning_provider,
    re-evaluated fresh on every approval-card render -- a config change
    here takes effect on the very next request with no restart needed).
    """
    if uses_local_vision_provider():
        return (
            "This screenshot will be analyzed locally via Ollama -- it is NOT sent to any "
            "external model provider. The screen may currently show sensitive content "
            "(passwords, private messages, documents); review before approving."
        )
    return (
        "This screenshot will be sent to the model provider for analysis. The screen may "
        "currently show sensitive content (passwords, private messages, documents); review "
        "before approving."
    )


def _describe_image(png_bytes: bytes, question: str) -> str:
    """
    Routes to the configured vision provider: local Ollama (never leaves
    this machine) if ARK_SCREEN_READ_VISION_PROVIDER=ollama, otherwise
    model_gateway's normal active-provider describe_image_bytes() (Groq
    by default).
    """
    if uses_local_vision_provider():
        from app.model_gateway import get_provider
        return get_provider(LOCAL_VISION_PROVIDER_NAME).describe_image_bytes(
            png_bytes, mime_type="image/png", prompt=question
        )
    from app.model_gateway import describe_image_bytes
    return describe_image_bytes(png_bytes, mime_type="image/png", question=question)


def _foreground_process_image() -> str:
    """
    Real owning process basename of the current foreground window,
    lowercased -- same minimal-access-right technique (GetForegroundWindow
    -> GetWindowThreadProcessId -> OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)
    -> GetModuleFileNameEx -> CloseHandle) app.desktop_awareness.py already
    uses for a different purpose. Returns "" (never raises) if nothing is
    in the foreground or the owning process can't be resolved -- an
    unresolvable foreground process is NOT treated as a denial here
    (that would make this tool fail closed on a mundane, frequent
    condition); the two actual denylists only match a real, named process.
    """
    try:
        import win32api
        import win32con
        import win32gui
        import win32process

        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return ""
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        handle = None
        try:
            handle = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            exe_path = win32process.GetModuleFileNameEx(handle, 0)
            return os.path.basename(exe_path).lower()
        finally:
            if handle is not None:
                win32api.CloseHandle(handle)
    except Exception:
        return ""


def _screen_capture_denial_reason() -> str:
    """Returns a non-empty reason if the CURRENT foreground app must never be captured, else ''."""
    from app.screen_capture_denylist_config import load_screen_capture_denylist

    foreground = _foreground_process_image()
    if not foreground:
        return ""
    if foreground in _HARD_DENIED_PROCESSES:
        return f"'{foreground}' is a credential/login prompt -- ARK never captures the screen while one is in the foreground."
    if foreground in load_screen_capture_denylist():
        return f"'{foreground}' is on the configured screen-capture denylist (config/screen_capture_denylist.json)."
    return ""


def ask_about_screen(question: str) -> dict:
    """
    Captures the current screen and asks the vision model `question`
    about it. Raises ValueError for an invalid question (an ordinary
    tool error) or RuntimeError if the current foreground app is denied
    (checked twice -- see module docstring). Returns
    {"answer": str, "denied_app": None}; never returns the image.
    """
    if not isinstance(question, str) or not question.strip():
        raise ValueError("question is required and must be a non-empty string.")
    question = question.strip()
    if len(question) > MAX_QUESTION_LENGTH:
        raise ValueError(f"question is too long ({len(question)} chars, max {MAX_QUESTION_LENGTH}).")

    reason = _screen_capture_denial_reason()
    if reason:
        raise RuntimeError(f"Refusing to capture the screen right now: {reason}")

    from app.screen_capture import capture_screen_png

    png_bytes = capture_screen_png()

    # Re-check immediately before the call that actually leaves this
    # process (the vision API request) -- the foreground app may have
    # changed in the moments since the check above.
    reason = _screen_capture_denial_reason()
    if reason:
        raise RuntimeError(f"Refusing to analyze the screen right now: {reason}")

    answer = _describe_image(png_bytes, question)
    del png_bytes  # explicit, even though it would go out of scope anyway -- never retained, never logged
    return {"answer": answer}
