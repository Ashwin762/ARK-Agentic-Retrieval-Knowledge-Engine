"""
Structural proof that the new Electron wake-word/push-to-talk plumbing
(electron/wakeWordSupervisor.js, electron/main.js's voice-related code,
electron/preload.js, and useJarvisVoice.ts's Electron-only branches)
never references an approve/deny/route-intent/submit-task identifier or
HTTP path. These files only ever: spawn/parse app/voice_wake_service.py's
events, forward a transcript string to the existing onTranscript callback,
or toggle the existing push-to-talk capture -- the same methodology as
tests/test_approval_card_read_aloud_never_approves.py and tests/
test_voice_wake_service.py's AST check, applied to the Electron side.
"""

import os

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FORBIDDEN_IDENTIFIERS = [
    "onApprove", "onDeny", "/approve", "/deny", "approveTask", "denyTask",
    "route-intent", "routeIntent", "submitTask", "/tasks/",
]

FILES_TO_CHECK = [
    os.path.join(REPO_ROOT, "electron", "wakeWordSupervisor.js"),
    os.path.join(REPO_ROOT, "electron", "preload.js"),
]


def _read(path: str) -> str:
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def test_wake_word_supervisor_and_preload_never_reference_approval_or_routing():
    for path in FILES_TO_CHECK:
        source = _read(path)
        found = [name for name in FORBIDDEN_IDENTIFIERS if name in source]
        assert not found, f"{path} references approval/routing machinery: {found}"


def test_main_js_voice_wiring_never_calls_approve_deny_or_route_intent():
    """main.js DOES legitimately call other backend endpoints (approvals
    GET for notifications, reminders) -- scope the check to the
    voice-specific functions only, not the whole file."""
    source = _read(os.path.join(REPO_ROOT, "electron", "main.js"))

    import re
    for func_name in ["onWakeWordEvent", "updateTrayIndicator", "setWakeWordEnabled", "registerPttHotkey"]:
        match = re.search(rf"function\s+{func_name}\s*\([^)]*\)\s*{{", source)
        assert match, f"could not find function '{func_name}' in electron/main.js"
        depth = 1
        i = match.end()
        start = i
        while depth > 0:
            if source[i] == "{":
                depth += 1
            elif source[i] == "}":
                depth -= 1
            i += 1
        body = source[start:i - 1]
        found = [name for name in FORBIDDEN_IDENTIFIERS if name in body]
        assert not found, f"electron/main.js's {func_name}() references approval/routing machinery: {found}"


def test_use_jarvis_voice_electron_effects_never_call_approve_deny_or_route_intent():
    """Scopes to the two new Electron-only effects (guarded by `if
    (!arkElectron) return;`) -- onTranscript/startPushToTalk/stopPushToTalk
    are pre-existing, already-safe callbacks this file always had; the
    check is that the NEW wiring doesn't add a second, parallel path to
    approval/routing."""
    path = os.path.join(REPO_ROOT, "frontend", "src", "hooks", "useJarvisVoice.ts")
    source = _read(path)

    import re
    for marker in ["arkElectron.onVoiceEvent", "arkElectron.onPttToggle"]:
        idx = source.index(marker)
        # Walk back to the nearest `useEffect(() => {` before this marker,
        # then forward to its matching closing `}, [`.
        effect_start = source.rindex("useEffect(() => {", 0, idx)
        brace_start = source.index("{", effect_start)
        depth = 1
        i = brace_start + 1
        while depth > 0:
            if source[i] == "{":
                depth += 1
            elif source[i] == "}":
                depth -= 1
            i += 1
        body = source[brace_start + 1:i - 1]
        found = [name for name in FORBIDDEN_IDENTIFIERS if name in body]
        assert not found, f"useJarvisVoice.ts's effect containing '{marker}' references approval/routing machinery: {found}"
