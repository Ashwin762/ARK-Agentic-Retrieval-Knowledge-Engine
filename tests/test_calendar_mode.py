"""
Deterministic (mocked googleapiclient service + mocked credentials,
ZERO real Google calls) tests of app.calendar_mode -- data minimization,
the real events().list() call shape, and the not-connected error path.
"""

import pytest

import app.calendar_mode as calendar_mode


class _FakeEventsList:
    def __init__(self, response, captured_kwargs):
        self._response = response
        self._captured_kwargs = captured_kwargs

    def execute(self):
        return self._response


class _FakeEvents:
    def __init__(self, response, captured_kwargs):
        self._response = response
        self._captured_kwargs = captured_kwargs

    def list(self, **kwargs):
        self._captured_kwargs.update(kwargs)
        return _FakeEventsList(self._response, self._captured_kwargs)


class _FakeCalendarService:
    def __init__(self, response, captured_kwargs):
        self._response = response
        self._captured_kwargs = captured_kwargs

    def events(self):
        return _FakeEvents(self._response, self._captured_kwargs)


_RAW_EVENT = {
    "summary": "Team standup",
    "start": {"dateTime": "2026-01-01T09:00:00Z"},
    "end": {"dateTime": "2026-01-01T09:15:00Z"},
    "location": "Room 4",
    "description": "FULL AGENDA: ...",  # must never survive minimization
    "attendees": [{"email": "someone@example.com"}],  # must never survive minimization
}


@pytest.fixture
def mock_service(monkeypatch):
    captured_kwargs = {}
    response = {"items": [_RAW_EVENT]}
    monkeypatch.setattr(calendar_mode, "_build_calendar_service", lambda creds: _FakeCalendarService(response, captured_kwargs))
    monkeypatch.setattr("app.google_oauth.get_credentials", lambda: object())
    monkeypatch.setattr(calendar_mode, "summarize_untrusted_content", lambda label, items: f"summary of {len(items)} {label}")
    return captured_kwargs


def test_get_today_events_minimizes_fields(mock_service):
    result = calendar_mode.get_today_events()
    assert result["events"] == [{
        "title": "Team standup",
        "start": "2026-01-01T09:00:00Z",
        "end": "2026-01-01T09:15:00Z",
        "location": "Room 4",
    }]
    # Data minimization: description/attendees must never appear.
    assert "description" not in result["events"][0]
    assert "attendees" not in result["events"][0]
    assert "FULL AGENDA" not in str(result)
    assert "someone@example.com" not in str(result)


def test_get_today_events_calls_list_read_only(mock_service):
    calendar_mode.get_today_events()
    assert mock_service["calendarId"] == "primary"
    assert mock_service["singleEvents"] is True


def test_get_today_events_raises_clear_error_when_not_connected(monkeypatch):
    monkeypatch.setattr("app.google_oauth.get_credentials", lambda: None)
    with pytest.raises(calendar_mode.CalendarError, match="not connected"):
        calendar_mode.get_today_events()


def test_get_upcoming_events_passes_days_through(mock_service):
    result = calendar_mode.get_upcoming_events(days=14)
    assert result["days"] == 14


def test_get_upcoming_events_rejects_out_of_range_days(mock_service):
    with pytest.raises(calendar_mode.CalendarError):
        calendar_mode.get_upcoming_events(days=0)
    with pytest.raises(calendar_mode.CalendarError):
        calendar_mode.get_upcoming_events(days=31)


def test_get_upcoming_events_raises_clear_error_when_not_connected(monkeypatch):
    monkeypatch.setattr("app.google_oauth.get_credentials", lambda: None)
    with pytest.raises(calendar_mode.CalendarError, match="not connected"):
        calendar_mode.get_upcoming_events(days=7)


def test_minimize_event_handles_missing_fields_gracefully():
    minimized = calendar_mode._minimize_event({})
    assert minimized["title"] == "(no title)"
    assert minimized["start"] == ""
    assert minimized["location"] == ""
