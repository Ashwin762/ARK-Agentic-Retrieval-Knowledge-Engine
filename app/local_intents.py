"""
Local, ZERO-LLM intent matcher for the simplest requests (M13): time, date,
timer, volume, mute, media keys, brightness, and opening a known app.

Strict by design: each pattern must match the WHOLE utterance (after
stripping a few filler words), so "what time is the meeting tomorrow" or
"open the notepad file on my desktop" never match and go to the normal
planner. A match only picks a tool and its arguments -- AgentRuntime turns
it into a one-step plan that runs through the exact same
PermissionEngine -> ApprovalManager -> ExecutionBoundary path as any
planner-produced plan. This module has no authority to execute anything.

Used by AgentRuntime._create_plan (before the BM25 fast path and the LLM
planner) and by the Windows assistant (to skip the LLM intent router).
"""

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, Optional

from app.fast_path_extractors import extract_create_reminder


@dataclass(frozen=True)
class LocalIntent:
    tool_name: str
    arguments: Dict[str, Any] = field(default_factory=dict)


_LEADING_FILLERS = re.compile(
    r"^(?:(?:hey|ok|okay)\s+(?:ark|jarvis)\s+|ark\s+|jarvis\s+|please\s+|"
    r"(?:can|could|would|will)\s+you\s+(?:please\s+)?|i\s+want\s+to\s+|i'd\s+like\s+to\s+)+"
)
_TRAILING_FILLERS = re.compile(r"(?:\s+(?:please|for me|now|right now|thanks|thank you))+$")

_UNITS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
          "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
          "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "a": 1, "an": 1}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
         "ninety": 90}
_NUMBER_WORD = r"(?:" + "|".join(sorted(list(_UNITS) + list(_TENS) + ["hundred", "half"], key=len, reverse=True)) + r")"
_NUMBER = rf"(\d{{1,3}}|{_NUMBER_WORD}(?:[\s-]{_NUMBER_WORD})?|one hundred|a hundred)"


def normalize(text: str) -> str:
    t = (text or "").lower().strip()
    t = t.replace("’", "'")
    t = re.sub(r"[^\w\s%'-]", " ", t)  # drop punctuation except % ' -
    t = re.sub(r"\s+", " ", t).strip()
    for _ in range(3):
        t = _LEADING_FILLERS.sub("", t).strip()
        t = _TRAILING_FILLERS.sub("", t).strip()
    return t


def parse_number(raw: str) -> Optional[int]:
    raw = (raw or "").strip().lower().replace("-", " ")
    if raw.isdigit():
        return int(raw)
    if raw in ("hundred", "one hundred", "a hundred"):
        return 100
    parts = raw.split()
    if len(parts) == 1:
        return _UNITS.get(parts[0], _TENS.get(parts[0]))
    if len(parts) == 2 and parts[0] in _TENS and parts[1] in _UNITS and _UNITS[parts[1]] < 10:
        return _TENS[parts[0]] + _UNITS[parts[1]]
    return None


# ── patterns (whole utterance) ─────────────────────────────────────────
_TIME = re.compile(r"^(?:what(?:'s| is) the time|what time is it|tell me the time|(?:the )?current time|time)$")
_DATE = re.compile(
    r"^(?:what(?:'s| is) (?:the date|today's date|the date today)|what day is (?:it|today)|"
    r"what(?:'s| is) today|tell me the date|today's date|(?:the )?date today)$"
)
_VOLUME = re.compile(rf"^(?:(?:set|change|turn|put)\s+)?(?:the\s+)?(?:system\s+)?volume\s+(?:to|at)\s+{_NUMBER}(?:\s*%|\s+percent)?$")
_VOLUME_SHORT = re.compile(rf"^volume\s+{_NUMBER}(?:\s*%|\s+percent)?$")
_MUTE = re.compile(r"^(mute|unmute)(?:\s+(?:the\s+)?(?:volume|sound|audio|computer|speakers))?$")
_BRIGHTNESS = re.compile(
    rf"^(?:(?:set|change|turn|put)\s+)?(?:the\s+)?(?:screen\s+|display\s+)?brightness\s+(?:to|at)\s+{_NUMBER}(?:\s*%|\s+percent)?$"
)
_MEDIA_PLAY_PAUSE = re.compile(r"^(?:play|pause|resume)(?:\s+(?:the\s+)?(?:music|media|song|playback|track))?$")
_MEDIA_NEXT = re.compile(r"^(?:(?:play\s+)?(?:the\s+)?next(?:\s+(?:song|track))?|skip(?:\s+(?:this\s+)?(?:song|track))?)$")
_MEDIA_PREV = re.compile(r"^(?:(?:play\s+)?(?:the\s+)?(?:previous|last)\s+(?:song|track)|go back(?:\s+a)?\s+(?:song|track)|previous)$")
_TIMER = re.compile(
    rf"^(?:(?:set|start|create|make)\s+)?(?:a\s+|an\s+)?(?:timer\s+(?:for\s+)?{_NUMBER}\s+(second|sec|minute|min|hour|hr)s?"
    rf"|{_NUMBER}[\s-](second|sec|minute|min|hour|hr)s?\s+timer)$"
)
_HALF_TIMER = re.compile(r"^(?:(?:set|start|create|make)\s+)?(?:a\s+)?timer\s+for\s+(?:half an|a half)\s+hour$|^(?:(?:set|start)\s+)?a\s+half[\s-]hour\s+timer$")
_REMINDER = re.compile(r"^remind me\s+(?:in|after)\s+.+?\s+to\s+.+$")
_OPEN = re.compile(r"^(?:open|launch|start|run)\s+(?:up\s+)?(?:the\s+)?(?:app\s+)?(.+?)(?:\s+app)?$")

# Spoken names -> launch_known_application app_id.
KNOWN_APP_NAMES = {
    "notepad": "notepad",
    "calculator": "calc", "calc": "calc", "the calculator": "calc",
    "vs code": "code", "vscode": "code", "visual studio code": "code", "code": "code",
    "chrome": "chrome", "google chrome": "chrome",
    "file explorer": "explorer", "explorer": "explorer", "windows explorer": "explorer", "files": "explorer",
}
_UNIT_SECONDS = {"second": 1, "sec": 1, "minute": 60, "min": 60, "hour": 3600, "hr": 3600}
MAX_TIMER_SECONDS = 24 * 3600


# S3: "delete <full path>" always means the Recycle Bin (recycle_file), never a
# permanent delete. Matched on the raw text, before normalize() lowercases it.
_DELETE_PATH = re.compile(
    r"""^(?:please\s+)?(?:delete|remove|erase|trash|bin|get\s+rid\s+of)\s+(?:the\s+)?(?:file|folder|directory)?\s*"""
    r"""["']?(?P<path>[A-Za-z]:[\\/][^"']*?)["']?\s*[.!]?$""", re.IGNORECASE)
_UNDO = re.compile(r"^(?:undo|undo (?:that|it|this)|undo (?:the )?last (?:thing|change|action|step)|put it back|take that back)$")
_UNDO_ID = re.compile(r"^undo (undo_[0-9a-f]{8,32})$")
# R2 rewind phrases (the user's own words only; the planner can't start a rewind)
_REWIND_SINCE = re.compile(r"^(?:undo|rewind|reverse) (?:everything|all of it|all your changes|all that) since (.+)$")
_REWIND_FROM = re.compile(r"^(?:undo|rewind) (?:everything )?(?:from|in|over) the last (.+)$")
_REWIND_REQUEST = re.compile(r"^(?:undo|rewind) (?:what you did (?:in|for) )?(?:that|the last) (?:request|task)$"
                             r"|^undo what you did (?:in|for) (?:that|the last) (?:request|task)$")
_REWIND_REQUEST_ID = re.compile(r"^undo what you did in request (task_[0-9a-z_]+)$")
_REWIND_CONVERSATION = re.compile(r"^(?:undo|rewind) everything (?:in|from) (?:this|our) conversation$")
_REWIND_ROUTINE = re.compile(r"^(?:undo|rewind) (?:the |my )?(.+?) (?:routine|automation)$")
_REDO_REWIND = re.compile(r"^(?:redo|undo) the (?:last )?rewind(?: (rwd_[0-9a-f]+))?$")
_REDO = re.compile(r"^(?:redo|redo (?:that|it)|do it again after all)$")


def _ago(span: str) -> str:
    """'hour' -> 'an hour ago', '20 minutes' -> '20 minutes ago'."""
    span = span.strip()
    if span in ("hour", "minute"):
        return f"an {span} ago" if span == "hour" else "a minute ago"
    return f"{span} ago"


def _timer(n_raw: str, unit: str) -> Optional[LocalIntent]:
    n = parse_number(n_raw)
    if n is None or n <= 0:
        return None
    seconds = n * _UNIT_SECONDS[unit]
    if seconds > MAX_TIMER_SECONDS:
        return None
    return LocalIntent("create_timer", {"seconds": seconds, "label": "Timer"})


# "research [this laptop | the demo folder] [with | without the web]: <question>"
_RESEARCH = re.compile(
    r"^\s*(?:hey\s+ark,?\s+)?research(?:\s+with\s+ark)?"
    r"(?:\s+(?:in\s+|on\s+)?(?P<scope>this laptop|my laptop|the laptop|laptop|the demo folder|demo folder|demo))?"
    r"(?:\s*,?\s+(?P<web>with|without)\s+(?:the\s+)?web)?\s*[:,\u2013\u2014-]?\s+(?P<q>.+?)\s*$",
    re.I | re.S)


def is_research_request(text: str) -> bool:
    """True for "research ...: <question>" (the router sends it to the agent)."""
    m = _RESEARCH.match(text) if isinstance(text, str) else None
    return bool(m and len(m.group("q").strip()) >= 3)


def match_local_intent(text: str, known_app_ids: Optional[Iterable[str]] = None,
                       now: Optional[datetime] = None) -> Optional[LocalIntent]:
    """Returns the one tool + arguments for a simple request, or None.
    `known_app_ids` (the launch_known_application allowlist) limits which
    "open X" requests match; None accepts every name in KNOWN_APP_NAMES."""
    m = _RESEARCH.match(text) if isinstance(text, str) else None
    if m and len(m.group("q").strip()) >= 3:
        # Research with ARK: read-only, one approval bound to scope, web and the private list
        from app.research import bind_arguments
        scope = "demo" if (m.group("scope") or "").lower().startswith("the demo") or \
            (m.group("scope") or "").lower().startswith("demo") else "laptop"
        web = (m.group("web") or "").lower() == "with"
        return LocalIntent("research", bind_arguments(m.group("q").strip(), scope=scope, web=web))
    m = _DELETE_PATH.match(text.strip()) if isinstance(text, str) else None
    if m and m.group("path").strip():
        return LocalIntent("recycle_file", {"path": m.group("path").strip()})
    t = normalize(text)
    if not t:
        return None
    m = _REWIND_SINCE.match(t)
    if m:
        return LocalIntent("plan_rewind", {"scope": "since", "since": m.group(1).strip()})
    m = _REWIND_FROM.match(t)
    if m:
        return LocalIntent("plan_rewind", {"scope": "since", "since": _ago(m.group(1))})
    m = _REWIND_REQUEST_ID.match(t)
    if m:
        return LocalIntent("plan_rewind", {"scope": "request", "task_id": m.group(1)})
    if _REWIND_REQUEST.match(t):
        return LocalIntent("plan_rewind", {"scope": "request"})
    if _REWIND_CONVERSATION.match(t):
        return LocalIntent("plan_rewind", {"scope": "conversation"})
    m = _REDO_REWIND.match(t)
    if m:
        args = {"scope": "redo"}
        if m.group(1):
            args["rewind_id"] = m.group(1)
        return LocalIntent("plan_rewind", args)
    m = _REWIND_ROUTINE.match(t)
    if m and m.group(1) not in ("that", "it", "this"):
        return LocalIntent("plan_rewind", {"scope": "routine", "routine_name": m.group(1)[:30]})
    if _UNDO.match(t):
        return LocalIntent("undo_action", {})
    m = _UNDO_ID.match(t)
    if m:  # R1: the ledger's Undo button for one specific action
        return LocalIntent("undo_action", {"undo_id": m.group(1)})
    if _REDO.match(t):
        return LocalIntent("undo_action", {"mode": "redo"})

    if _TIME.match(t):
        return LocalIntent("get_time", {})
    if _DATE.match(t):
        return LocalIntent("get_date", {})

    m = _VOLUME.match(t) or _VOLUME_SHORT.match(t)
    if m:
        n = parse_number(m.group(1))
        if n is not None and 0 <= n <= 100:
            return LocalIntent("set_system_volume", {"percent": n})
        return None
    m = _MUTE.match(t)
    if m:
        return LocalIntent("set_volume_mute", {"muted": m.group(1) == "mute"})
    m = _BRIGHTNESS.match(t)
    if m:
        n = parse_number(m.group(1))
        if n is not None and 0 <= n <= 100:
            return LocalIntent("set_screen_brightness", {"percent": n})
        return None

    if _MEDIA_NEXT.match(t):
        return LocalIntent("media_next", {})
    if _MEDIA_PREV.match(t):
        return LocalIntent("media_prev", {})
    if _MEDIA_PLAY_PAUSE.match(t):
        return LocalIntent("media_play_pause", {})

    if _HALF_TIMER.match(t):
        return LocalIntent("create_timer", {"seconds": 1800, "label": "Timer"})
    m = _TIMER.match(t)
    if m:
        if m.group(1) is not None:
            return _timer(m.group(1), m.group(2))
        return _timer(m.group(3), m.group(4))
    if _REMINDER.match(t):
        args = extract_create_reminder(text, now=now or datetime.now(timezone.utc))
        if args:
            return LocalIntent("create_reminder", args)
        return None

    m = _OPEN.match(t)
    if m:
        app_id = KNOWN_APP_NAMES.get(m.group(1).strip())
        allowed = None if known_app_ids is None else set(known_app_ids)
        if app_id and (allowed is None or app_id in allowed):
            return LocalIntent("launch_known_application", {"app_id": app_id})
    return None


def timer_fire_at(seconds: int, now: Optional[datetime] = None) -> str:
    return ((now or datetime.now(timezone.utc)) + timedelta(seconds=int(seconds))).isoformat()
