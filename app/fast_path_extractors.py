"""
Rule-based, ZERO-LLM argument extraction for the planner fast path (see
AgentRuntime._try_fast_path in app/agent_runtime.py). Each extractor
takes the raw goal text and returns a COMPLETE, schema-matching
arguments dict for its one tool, or None if the goal doesn't match a
confidently-parseable pattern -- in which case the caller falls back to
a small structured-extraction LLM call, and if THAT is also ambiguous,
to the full planner. Deliberately conservative: an extractor that isn't
sure returns None rather than guessing, because a guess here skips the
planner's own judgment, not just its LLM call.

This module NEVER itself decides to execute anything and has NO
authority over permission/approval/execution -- every arguments dict it
produces still goes through the exact same AgentPlan ->
_execute_via_boundary -> PermissionEngine -> ApprovalManager ->
ExecutionBoundary path a planner-produced one would, unmodified.

Covers exactly the five tool families named in this task's brief:
timer/reminder, volume (set + mute), note, open URL, list reminders.
"""

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Optional

# ---------------------------------------------------------------------------
# set_system_volume: {"percent": number}
# ---------------------------------------------------------------------------
_VOLUME_NUMBER_PATTERN = re.compile(r"\b(\d{1,3})\s*%?")


def extract_set_system_volume(goal: str) -> Optional[Dict[str, Any]]:
    text = goal.lower()
    if "mute" in text:
        return None  # "mute"/"unmute" belongs to set_volume_mute, not this tool
    if "volume" not in text:
        return None
    m = _VOLUME_NUMBER_PATTERN.search(text)
    if not m:
        return None
    try:
        percent = int(m.group(1))
    except ValueError:
        return None
    if not (0 <= percent <= 100):
        return None
    return {"percent": percent}


# ---------------------------------------------------------------------------
# set_volume_mute: {"muted": boolean}
# ---------------------------------------------------------------------------
def extract_set_volume_mute(goal: str) -> Optional[Dict[str, Any]]:
    text = goal.lower()
    if re.search(r"\bunmute\b", text):
        return {"muted": False}
    if re.search(r"\bmute\b", text):
        return {"muted": True}
    return None


# ---------------------------------------------------------------------------
# create_note: {"text": string}
# ---------------------------------------------------------------------------
_NOTE_PATTERNS = [
    re.compile(r"^(?:add|create|write|make)\s+(?:a\s+)?(?:note|to-?do)(?:\s+(?:that says|saying|to))?\s*:?\s*(.+)$", re.IGNORECASE),
    re.compile(r"^note\s+(?:that\s+)?:?\s*(.+)$", re.IGNORECASE),
]


def extract_create_note(goal: str) -> Optional[Dict[str, Any]]:
    text = goal.strip()
    for pattern in _NOTE_PATTERNS:
        m = pattern.match(text)
        if m:
            note_text = m.group(1).strip().strip("\"'").rstrip(".")
            if note_text:
                return {"text": note_text}
    return None


# ---------------------------------------------------------------------------
# create_reminder: {"text": string, "fire_at": ISO-8601 string}
# Only relative, digit-or-small-word offsets are handled -- an absolute
# time ("at 5pm", "tomorrow morning") is genuinely ambiguous (which day?
# which 5?) without more reasoning than a rule should attempt, so those
# correctly fall through to the structured-extraction LLM call / planner.
# ---------------------------------------------------------------------------
_WORD_NUMBERS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}
_NUMBER_WORD_ALT = "|".join(_WORD_NUMBERS.keys())
_UNIT_SECONDS = {"second": 1, "sec": 1, "minute": 60, "min": 60, "hour": 3600, "hr": 3600}

_TIMER_OFFSET_PATTERN = re.compile(
    rf"\b(?:in|for)\s+(\d+|{_NUMBER_WORD_ALT})\s*(second|sec|minute|min|hour|hr)s?\b",
    re.IGNORECASE,
)
_TIMER_OFFSET_PATTERN_2 = re.compile(
    rf"\b(\d+|{_NUMBER_WORD_ALT})\s*(second|sec|minute|min|hour|hr)s?\s+timer\b",
    re.IGNORECASE,
)
_REMINDER_TEXT_PATTERN = re.compile(r"remind me (?:in .+? |for .+? )?to (.+)$", re.IGNORECASE)


def _parse_number(raw: str) -> Optional[int]:
    raw = raw.lower()
    if raw.isdigit():
        return int(raw)
    return _WORD_NUMBERS.get(raw)


def _extract_relative_offset_seconds(text: str) -> Optional[int]:
    for pattern in (_TIMER_OFFSET_PATTERN, _TIMER_OFFSET_PATTERN_2):
        m = pattern.search(text)
        if m:
            n = _parse_number(m.group(1))
            unit = m.group(2).lower()
            if n is None or unit not in _UNIT_SECONDS:
                continue
            return n * _UNIT_SECONDS[unit]
    return None


def extract_create_reminder(goal: str, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    text = goal.strip()
    offset_seconds = _extract_relative_offset_seconds(text)
    if offset_seconds is None:
        return None

    now = now or datetime.now(timezone.utc)
    fire_at = (now + timedelta(seconds=offset_seconds)).isoformat()

    m = _REMINDER_TEXT_PATTERN.search(text)
    reminder_text = m.group(1).strip().rstrip(".!") if m else "Timer"
    if not reminder_text:
        return None
    return {"text": reminder_text, "fire_at": fire_at}


# ---------------------------------------------------------------------------
# list_reminders: {} -- no arguments, so there's nothing to extract; this
# extractor only ever runs once the complexity classifier has already
# confirmed list_reminders is the clear top tool match for the goal.
# ---------------------------------------------------------------------------
def extract_list_reminders(goal: str) -> Optional[Dict[str, Any]]:
    return {}


# ---------------------------------------------------------------------------
# open_url: {"url": "https://..."}. An explicit http:// scheme is left
# for the planner/the tool's own hard https-only gate to handle -- never
# silently rewritten here.
# ---------------------------------------------------------------------------
_URL_PATTERN = re.compile(r"https?://\S+|(?:www\.)?[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)+(?:/\S*)?", re.IGNORECASE)


def extract_open_url(goal: str) -> Optional[Dict[str, Any]]:
    text = goal.strip()
    m = _URL_PATTERN.search(text)
    if not m:
        return None
    url = m.group(0).rstrip(".,!?)\"'")
    if url.lower().startswith("http://"):
        return None
    if not url.lower().startswith("https://"):
        url = "https://" + url
    return {"url": url}


RULE_BASED_EXTRACTORS: Dict[str, Callable[[str], Optional[Dict[str, Any]]]] = {
    "set_system_volume": extract_set_system_volume,
    "set_volume_mute": extract_set_volume_mute,
    "create_note": extract_create_note,
    "create_reminder": extract_create_reminder,
    "list_reminders": extract_list_reminders,
    "open_url": extract_open_url,
}


def try_rule_based_extraction(tool_name: str, goal: str) -> Optional[Dict[str, Any]]:
    """Never raises -- any extractor failure is treated exactly like "no
    confident rule matched", i.e. the caller falls back further."""
    extractor = RULE_BASED_EXTRACTORS.get(tool_name)
    if extractor is None:
        return None
    try:
        return extractor(goal)
    except Exception:
        return None
