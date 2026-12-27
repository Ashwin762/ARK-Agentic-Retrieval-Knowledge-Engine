"""
Short spoken approval prompts (P1): one sentence naming the exact action,
then how to answer.

  LOW / MEDIUM:   "Set volume to 30? Say yes or tap confirm."
  HIGH/CRITICAL/unknown: "Open Notepad? Please confirm on screen."

Which ending is used comes only from app.voice_approval.accepts_spoken_consent
-- the same rule that decides whether a spoken yes is accepted at all, so
the prompt can never invite a "yes" that would be ignored. Argument values
come from the approval record (what the card shows); they're trimmed so a
long value can't turn the prompt back into a speech.
"""

from typing import Any, Dict

from app import voice_approval

SAY_YES = "Say yes or tap confirm."
CONFIRM_ON_SCREEN = "Please confirm on screen."
MAX_VALUE_CHARS = 40

APP_LABELS = {"notepad": "Notepad", "calc": "Calculator", "calculator": "Calculator", "explorer": "File Explorer",
              "code": "VS Code", "chrome": "Chrome"}


def _short(value: Any) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= MAX_VALUE_CHARS else text[:MAX_VALUE_CHARS].rsplit(" ", 1)[0] + "..."


def _duration(seconds: Any) -> str:
    """'5 minute' style (it reads "a 5 minute timer"); '' if unknown."""
    try:
        s = int(round(float(seconds)))
    except (TypeError, ValueError):
        return ""
    for unit, size in (("hour", 3600), ("minute", 60)):
        if s >= size and s % size == 0:
            return f"{s // size} {unit} "
    return f"{s} second "


def action_question(tool: str, args: Dict[str, Any]) -> str:
    a = args or {}
    if tool == "set_system_volume":
        return f"Set volume to {_short(a.get('percent'))}?"
    if tool == "set_screen_brightness":
        return f"Set brightness to {_short(a.get('percent'))}?"
    if tool == "set_volume_mute":
        return "Mute the sound?" if a.get("muted") else "Unmute the sound?"
    if tool == "media_play_pause":
        return "Play or pause media?"
    if tool == "media_next":
        return "Skip to the next track?"
    if tool == "media_prev":
        return "Go back a track?"
    if tool == "create_timer":
        return f"Start a {_duration(a.get('seconds'))}timer?"
    if tool == "create_reminder":
        return f"Set a reminder to {_short(a.get('text', 'do that'))}?"
    if tool in ("launch_known_application", "launch_application"):
        app_id = str(a.get("app_id") or "that app")
        return f"Open {APP_LABELS.get(app_id.lower(), _short(app_id))}?"
    if tool == "take_screenshot":
        return "Take a screenshot?"
    if tool in ("search_watched_folders", "search_file_contents"):
        return f"Search your files for {_short(a.get('query', 'that'))}?"
    if tool == "open_url":
        return "Open that web page?"
    return f"Use {tool.replace('_', ' ')}?" if tool else "Go ahead?"


def approval_prompt(approval: Dict[str, Any]) -> str:
    risk = str(approval.get("risk_level") or "unknown").lower()
    question = action_question(str(approval.get("tool_name") or ""), approval.get("arguments") or {})
    spoken_ok = voice_approval.accepts_spoken_consent(risk) and not voice_approval.click_only(approval)
    ending = SAY_YES if spoken_ok else CONFIRM_ON_SCREEN
    return f"{question} {ending}"
