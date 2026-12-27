"""
ARK-owned local reminders/timers store -- Phase 2 "daily skills" (see
docs/SIRI_ROADMAP.md). Same convention as app.notes_store: one flat
JSON file under the existing gitignored vector_store/ directory, never
a host filesystem write, never an arbitrary path.

"Firing" is deliberately NOT a background scheduler/thread -- it is a
computed property, re-derived every time due_reminders()/list_reminders()
is called, from comparing the stored fire_at timestamp to the real
wall clock. There is no state transition to miss and nothing to keep
running: a reminder a client never polls for simply stays "due"
forever until acknowledged, which is the correct, safe behavior (no
notification is silently lost to a missed background tick).

A reminder fires ONLY as a notification carrying its own stored text
and time -- nothing here ever executes, launches, or forwards that
text anywhere else. See api/main.py's polling endpoints for how the
Electron shell and the web console each turn a "due" reminder into an
actual OS/toast notification.
"""

import json
import os
import secrets
from datetime import datetime, timedelta, timezone

REMINDERS_PATH = os.path.join("vector_store", "reminders.json")

MAX_TEXT_LENGTH = 300
MAX_REMINDERS = 200
MAX_FUTURE = timedelta(days=365)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_fire_at(fire_at: str) -> datetime:
    if not isinstance(fire_at, str) or not fire_at.strip():
        raise ValueError("fire_at is required and must be a non-empty ISO-8601 datetime string.")
    try:
        parsed = datetime.fromisoformat(fire_at.strip())
    except ValueError:
        raise ValueError(f"fire_at '{fire_at}' is not a valid ISO-8601 datetime.")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _load() -> list:
    if not os.path.exists(REMINDERS_PATH):
        return []
    try:
        with open(REMINDERS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError, ValueError):
        return []


def _save(reminders: list) -> None:
    os.makedirs(os.path.dirname(REMINDERS_PATH), exist_ok=True)
    with open(REMINDERS_PATH, "w", encoding="utf-8") as f:
        json.dump(reminders, f, indent=2)


def _status(reminder: dict) -> str:
    if reminder.get("cancelled"):
        return "cancelled"
    if reminder.get("acknowledged"):
        return "acknowledged"
    fire_at = _parse_fire_at(reminder["fire_at"])
    return "due" if fire_at <= _now() else "pending"


def create_reminder(text: str, fire_at: str) -> dict:
    """
    Creates one reminder/timer. `fire_at` must be a real ISO-8601
    timestamp in the future -- the caller (the tool handler, filled by
    the planner from the goal text plus the current time now injected
    into its own prompt -- see app.agent_runtime._create_plan) is
    responsible for turning "in 10 minutes"/"at 5pm" into this concrete
    value; this store never interprets natural language itself.
    Raises ValueError on invalid input.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text is required and must be a non-empty string.")
    text = text.strip()
    if len(text) > MAX_TEXT_LENGTH:
        raise ValueError(f"text is too long ({len(text)} chars, max {MAX_TEXT_LENGTH}).")

    parsed_fire_at = _parse_fire_at(fire_at)
    now = _now()
    if parsed_fire_at <= now:
        raise ValueError("fire_at must be in the future.")
    if parsed_fire_at - now > MAX_FUTURE:
        raise ValueError(f"fire_at is too far in the future (max {MAX_FUTURE.days} days).")

    reminders = _load()
    if len([r for r in reminders if not r.get("cancelled")]) >= MAX_REMINDERS:
        raise ValueError(f"Already at the {MAX_REMINDERS}-reminder limit -- cancel an existing one first.")

    reminder = {
        "id": secrets.token_hex(6),
        "text": text,
        "fire_at": parsed_fire_at.isoformat(),
        "created_at": now.isoformat(),
        "cancelled": False,
        "acknowledged": False,
    }
    reminders.append(reminder)
    _save(reminders)
    return {**reminder, "status": _status(reminder)}


def list_reminders() -> list:
    """Every non-cancelled reminder, soonest-first, each with a computed 'status'."""
    reminders = [r for r in _load() if not r.get("cancelled")]
    reminders.sort(key=lambda r: r["fire_at"])
    return [{**r, "status": _status(r)} for r in reminders]


def due_reminders() -> list:
    """Reminders whose fire_at has passed and that haven't been acknowledged yet -- polled by api/main.py's notification endpoint."""
    return [r for r in list_reminders() if r["status"] == "due"]


def cancel_reminder(reminder_id: str) -> bool:
    """Marks one reminder cancelled=True. Returns False (not an error) if reminder_id doesn't exist."""
    reminders = _load()
    for r in reminders:
        if r.get("id") == reminder_id:
            r["cancelled"] = True
            _save(reminders)
            return True
    return False


def acknowledge_reminder(reminder_id: str) -> bool:
    """Marks one due reminder acknowledged=True so it stops appearing as 'due'. Returns False if reminder_id doesn't exist."""
    reminders = _load()
    for r in reminders:
        if r.get("id") == reminder_id:
            r["acknowledged"] = True
            _save(reminders)
            return True
    return False
