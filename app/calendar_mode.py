"""
Google Calendar, READ-ONLY (Phase 4). Only ever calls events().list()
(a read). No insert/update/patch/delete/import/move/watch method is
called anywhere in this file -- see tests/test_google_structural_
read_only.py's AST scan for the structural proof, not just this
sentence's promise.

Data minimization (item 4): only title/start/end/location are kept from
the real Calendar API response. No attendee list, no description body,
no attachments, no conferencing/meeting-link data, no organizer email --
none of that is read into this process at all, let alone returned.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

from app.google_config import DEFAULT_CALENDAR_UPCOMING_DAYS
from app.google_untrusted_content import neutralize_untrusted_text, summarize_untrusted_content


class CalendarError(Exception):
    """Raised when Calendar access fails (not connected, API error, etc.)."""


def _build_calendar_service(credentials):
    from googleapiclient.discovery import build
    return build("calendar", "v3", credentials=credentials, cache_discovery=False)


def _extract_time(value: Dict[str, Any]) -> str:
    """Calendar events use 'dateTime' for timed events, 'date' for
    all-day events -- this returns whichever is present, verbatim."""
    return value.get("dateTime") or value.get("date") or ""


def _minimize_event(raw_event: Dict[str, Any]) -> Dict[str, Any]:
    """Keeps ONLY title/start/end/location -- everything else in the
    real API response (attendees, description, attachments, organizer,
    conferencing data, ...) is discarded here, never returned further."""
    return {
        "title": neutralize_untrusted_text(raw_event.get("summary") or "(no title)"),
        "start": _extract_time(raw_event.get("start") or {}),
        "end": _extract_time(raw_event.get("end") or {}),
        "location": neutralize_untrusted_text(raw_event.get("location") or ""),
    }


def _fetch_events(credentials, time_min: datetime, time_max: datetime) -> List[Dict[str, Any]]:
    service = _build_calendar_service(credentials)
    response = service.events().list(
        calendarId="primary",
        timeMin=time_min.isoformat(),
        timeMax=time_max.isoformat(),
        singleEvents=True,
        orderBy="startTime",
    ).execute()
    return [_minimize_event(e) for e in (response.get("items") or [])]


def get_today_events() -> Dict[str, Any]:
    """
    Real events for the next 24 hours from now (a simple, unambiguous
    "today" window that works regardless of calendar timezone
    configuration). Returns {"events": [...], "message": str}.
    """
    from app.google_oauth import get_credentials

    credentials = get_credentials()
    if credentials is None:
        raise CalendarError("Google Calendar is not connected. Use the Connect action in the Google card first.")

    now = datetime.now(timezone.utc)
    events = _fetch_events(credentials, now, now + timedelta(hours=24))
    message = summarize_untrusted_content("calendar events", events)
    return {"events": events, "message": message}


def get_upcoming_events(days: int = DEFAULT_CALENDAR_UPCOMING_DAYS) -> Dict[str, Any]:
    """
    Real events over the next `days` days from now. Returns
    {"events": [...], "days": int, "message": str}.
    """
    from app.google_oauth import get_credentials

    if not isinstance(days, int) or days < 1 or days > 30:
        raise CalendarError("days must be an integer between 1 and 30.")

    credentials = get_credentials()
    if credentials is None:
        raise CalendarError("Google Calendar is not connected. Use the Connect action in the Google card first.")

    now = datetime.now(timezone.utc)
    events = _fetch_events(credentials, now, now + timedelta(days=days))
    message = summarize_untrusted_content("calendar events", events)
    return {"events": events, "days": days, "message": message}
