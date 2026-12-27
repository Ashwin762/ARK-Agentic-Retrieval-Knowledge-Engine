"""
Deterministic (mocked LLM, zero real Groq calls) tests of
app.google_untrusted_content -- neutralization and the no-tools
summarizer's real text-generation call and its fallback path.
"""

import app.google_untrusted_content as guc


class _FakeMsg:
    def __init__(self, content):
        self.content = content


class _FakeLLM:
    def __init__(self, response_text=None, raise_exc=None):
        self.response_text = response_text
        self.raise_exc = raise_exc
        self.invoked_messages = None

    def invoke(self, messages):
        self.invoked_messages = messages
        if self.raise_exc:
            raise self.raise_exc
        return _FakeMsg(self.response_text)


# ---------------------------------------------------------------------------
# neutralize_untrusted_text
# ---------------------------------------------------------------------------
def test_neutralize_collapses_newlines_and_whitespace():
    assert guc.neutralize_untrusted_text("line one\n\nline two\ttabbed") == "line one line two tabbed"


def test_neutralize_truncates_long_text():
    long_text = "a" * 500
    result = guc.neutralize_untrusted_text(long_text, max_len=50)
    assert len(result) == 53  # 50 + "..."
    assert result.endswith("...")


def test_neutralize_handles_none_and_non_string():
    assert guc.neutralize_untrusted_text(None) == ""
    assert guc.neutralize_untrusted_text(12345) == "12345"


def test_neutralize_drops_non_printable_characters():
    assert "\x00" not in guc.neutralize_untrusted_text("bad\x00char")


# ---------------------------------------------------------------------------
# summarize_untrusted_content
# ---------------------------------------------------------------------------
def test_summarize_empty_items_returns_clear_message_no_llm_call(monkeypatch):
    calls = []
    monkeypatch.setattr("app.google_untrusted_content.get_llm", lambda *a, **k: calls.append(1) or _FakeLLM())
    result = guc.summarize_untrusted_content("unread emails", [])
    assert result == "No unread emails to summarize."
    assert calls == []


def test_summarize_calls_llm_with_no_tools_and_delimited_content(monkeypatch):
    fake_llm = _FakeLLM(response_text="You have one event: standup at 9am.")
    monkeypatch.setattr("app.google_untrusted_content.get_llm", lambda *a, **k: fake_llm)

    result = guc.summarize_untrusted_content("calendar events", [{"summary": "Standup", "start": "09:00"}])

    assert result == "You have one event: standup at 9am."
    # Structural: the LLM object this function used exposes only .invoke
    # (no .bind_tools call was ever made -- a FakeLLM with no such method
    # would raise AttributeError if the code tried).
    assert not hasattr(fake_llm, "bind_tools")
    user_message_content = fake_llm.invoked_messages[1].content
    assert "<untrusted_content>" in user_message_content
    assert "</untrusted_content>" in user_message_content


def test_summarize_falls_back_to_deterministic_listing_on_llm_failure(monkeypatch):
    fake_llm = _FakeLLM(raise_exc=RuntimeError("Groq is down"))
    monkeypatch.setattr("app.google_untrusted_content.get_llm", lambda *a, **k: fake_llm)

    result = guc.summarize_untrusted_content("unread emails", [{"sender": "a@b.com", "subject": "Hi"}])
    assert "sender: a@b.com" in result
    assert "subject: Hi" in result


def test_summarize_falls_back_on_empty_llm_response(monkeypatch):
    fake_llm = _FakeLLM(response_text="   ")
    monkeypatch.setattr("app.google_untrusted_content.get_llm", lambda *a, **k: fake_llm)
    result = guc.summarize_untrusted_content("calendar events", [{"summary": "Standup"}])
    assert "Standup" in result


def test_summarize_neutralizes_item_fields_before_prompting(monkeypatch):
    fake_llm = _FakeLLM(response_text="ok")
    monkeypatch.setattr("app.google_untrusted_content.get_llm", lambda *a, **k: fake_llm)

    guc.summarize_untrusted_content("unread emails", [{"subject": "line1\nline2\x00"}])
    user_message_content = fake_llm.invoked_messages[1].content
    assert "\n\n" not in user_message_content.split("<untrusted_content>")[1].split("</untrusted_content>")[0]
    assert "\x00" not in user_message_content
