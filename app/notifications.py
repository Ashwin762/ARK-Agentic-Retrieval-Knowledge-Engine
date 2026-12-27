"""
S2: show_notification (capability assistant.notify, LOW, no flag).

ARK's own notification, shown by the tray assistant: the assistant is the
one alert owner (it already shows reminders), so the backend only queues
the text here and the assistant's reminder poll takes it
(POST /api/v1/agent/notifications/take). Nothing is written to disk.

The text comes from the model, so it's treated as untrusted display text:
control characters removed, one line, at most 120 characters, always shown
with the fixed prefix "ARK note: ", at most 3 per minute, and refused if it
reads like a request for approval, permission, a password or a confirmation
(a toast must never look like a security prompt).
"""

import re
import threading
import time
from collections import deque
from typing import Any, Deque, Dict, List

MAX_CHARS = 120
PREFIX = "ARK note: "
# Wording that could make a toast look like an approval or sign-in prompt.
_PROMPT_LIKE = re.compile(
    r"approv|permission|permit|passw|passcode|pass\s*code|\bpin\b|allow|confirm|consent|authori[sz]|"
    r"\bgrant|credential|sign[\s-]*in|log[\s-]*in|verify|verification|\bclick\b|\btap\b|"
    r"\bsay yes\b|\bok to\b|unlock|security\s*code|2fa|otp|one[\s-]time",
    re.IGNORECASE)
MAX_PER_MINUTE = 3
MAX_QUEUED = 20
_queue: Deque[Dict[str, Any]] = deque(maxlen=MAX_QUEUED)
_sent: Deque[float] = deque()
_lock = threading.Lock()
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f​-‏‪-‮⁦-⁩]")


class NotificationError(Exception):
    pass


def clean(text: Any) -> str:
    if not isinstance(text, str):
        raise NotificationError("Say what the notification should say.")
    text = " ".join(_CONTROL.sub(" ", text).split())
    if not text:
        raise NotificationError("The notification text is empty.")
    if _PROMPT_LIKE.search(text):
        raise NotificationError("That notification reads like a permission or sign-in prompt, so I won't show it.")
    if len(text) > MAX_CHARS:
        text = text[: MAX_CHARS - 1].rstrip() + "…"
    return text


def show_notification(arguments: Dict[str, Any], clock=time.monotonic) -> Dict[str, Any]:
    text = clean(arguments.get("text"))
    now = clock()
    with _lock:
        while _sent and now - _sent[0] > 60:
            _sent.popleft()
        if len(_sent) >= MAX_PER_MINUTE:
            raise NotificationError("That's enough notifications for now (at most 3 a minute).")
        _sent.append(now)
        _queue.append({"text": PREFIX + text, "queued_at": time.time()})
    return {"message": "Notification shown.", "text": PREFIX + text}


def take() -> List[Dict[str, Any]]:
    with _lock:
        items = list(_queue)
        _queue.clear()
    return items


def _reset_for_tests() -> None:
    with _lock:
        _queue.clear()
        _sent.clear()
