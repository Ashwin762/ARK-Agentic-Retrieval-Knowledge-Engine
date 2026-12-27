"""
Deterministic (mocked googleapiclient service + mocked credentials,
ZERO real Google calls) tests of app.email_mode -- data minimization
(metadata-only fetch, no body/attachments), the real messages().list()/
get() call shape, and the not-connected error path.
"""

import pytest

import app.email_mode as email_mode


class _FakeExecute:
    def __init__(self, response):
        self._response = response

    def execute(self):
        return self._response


class _FakeMessages:
    def __init__(self, list_response, get_responses_by_id, captured_get_kwargs):
        self._list_response = list_response
        self._get_responses_by_id = get_responses_by_id
        self._captured_get_kwargs = captured_get_kwargs

    def list(self, **kwargs):
        return _FakeExecute(self._list_response)

    def get(self, **kwargs):
        self._captured_get_kwargs.append(kwargs)
        return _FakeExecute(self._get_responses_by_id[kwargs["id"]])


class _FakeUsers:
    def __init__(self, list_response, get_responses_by_id, captured_get_kwargs):
        self._messages = _FakeMessages(list_response, get_responses_by_id, captured_get_kwargs)

    def messages(self):
        return self._messages


class _FakeGmailService:
    def __init__(self, list_response, get_responses_by_id, captured_get_kwargs):
        self._users = _FakeUsers(list_response, get_responses_by_id, captured_get_kwargs)

    def users(self):
        return self._users


_RAW_MESSAGE = {
    "id": "msg1",
    "snippet": "Short preview of the email...",
    "payload": {
        "headers": [
            {"name": "From", "value": "alice@example.com"},
            {"name": "Subject", "value": "Project update"},
            {"name": "Date", "value": "Mon, 1 Jan 2026 09:00:00 +0000"},
            {"name": "X-Full-Body-Marker", "value": "SHOULD NEVER BE READ"},
        ]
    },
}


@pytest.fixture
def mock_service(monkeypatch):
    captured_get_kwargs = []
    list_response = {"messages": [{"id": "msg1"}]}
    get_responses_by_id = {"msg1": _RAW_MESSAGE}
    monkeypatch.setattr(
        email_mode, "_build_gmail_service",
        lambda creds: _FakeGmailService(list_response, get_responses_by_id, captured_get_kwargs),
    )
    monkeypatch.setattr("app.google_oauth.get_credentials", lambda: object())
    monkeypatch.setattr(email_mode, "summarize_untrusted_content", lambda label, items: f"summary of {len(items)} {label}")
    return captured_get_kwargs


def test_get_unread_summary_minimizes_fields(mock_service):
    result = email_mode.get_unread_summary()
    assert result["messages"] == [{
        "sender": "alice@example.com",
        "subject": "Project update",
        "date": "Mon, 1 Jan 2026 09:00:00 +0000",
        "snippet": "Short preview of the email...",
    }]


def test_get_unread_summary_fetches_metadata_only_never_full_body(mock_service):
    email_mode.get_unread_summary()
    assert len(mock_service) == 1
    assert mock_service[0]["format"] == "metadata"
    assert set(mock_service[0]["metadataHeaders"]) == {"From", "Subject", "Date"}


def test_get_unread_summary_uses_is_unread_query(monkeypatch):
    captured_list_kwargs = {}

    class _FakeMessagesCapture(_FakeMessages):
        def list(self, **kwargs):
            captured_list_kwargs.update(kwargs)
            return _FakeExecute({"messages": []})

    class _FakeUsersCapture(_FakeUsers):
        def __init__(self):
            self._messages = _FakeMessagesCapture({"messages": []}, {}, [])

    class _FakeServiceCapture(_FakeGmailService):
        def __init__(self):
            self._users = _FakeUsersCapture()

    monkeypatch.setattr(email_mode, "_build_gmail_service", lambda creds: _FakeServiceCapture())
    monkeypatch.setattr("app.google_oauth.get_credentials", lambda: object())
    email_mode.get_unread_summary(max_results=5)
    assert captured_list_kwargs["q"] == "is:unread"
    assert captured_list_kwargs["maxResults"] == 5


def test_get_unread_summary_raises_clear_error_when_not_connected(monkeypatch):
    monkeypatch.setattr("app.google_oauth.get_credentials", lambda: None)
    with pytest.raises(email_mode.EmailError, match="not connected"):
        email_mode.get_unread_summary()


def test_get_unread_summary_rejects_out_of_range_max_results(mock_service):
    with pytest.raises(email_mode.EmailError):
        email_mode.get_unread_summary(max_results=0)
    with pytest.raises(email_mode.EmailError):
        email_mode.get_unread_summary(max_results=51)


def test_minimize_message_handles_missing_headers_gracefully():
    minimized = email_mode._minimize_message({"snippet": "", "payload": {"headers": []}})
    assert minimized["sender"] == "(unknown sender)"
    assert minimized["subject"] == "(no subject)"
