"""
Deterministic (mocked LLM/classifier, zero real Groq calls) tests that
app.orchestrator.route_and_execute's new on_token parameter reaches
exactly the three streamable categories (general_chat, web_search,
document_qa's first generation attempt) and is silently unused for
every other category -- see app.orchestrator.route_and_execute's own
docstring for why.
"""

from app import orchestrator


class FakeMsg:
    def __init__(self, content):
        self.content = content


class FakeLLM:
    def __init__(self, response_text):
        self.response_text = response_text

    def invoke(self, messages):
        return FakeMsg(self.response_text)


def _classifier_returning(category: str):
    return FakeLLM(f'{{"category": "{category}", "reason": "test"}}')


def test_general_chat_forwards_on_token(monkeypatch):
    monkeypatch.setattr(orchestrator, "llm", _classifier_returning("general_chat"))
    received = []
    monkeypatch.setattr(orchestrator, "chat", lambda message, on_token=None: (received.append(on_token), "answer")[1])
    result = orchestrator.route_and_execute("hello", on_token=lambda d: None)
    assert result["category"] == "general_chat"
    assert received[0] is not None


def test_web_search_forwards_on_token(monkeypatch):
    monkeypatch.setattr(orchestrator, "llm", _classifier_returning("web_search"))
    received = []
    monkeypatch.setattr(orchestrator, "ask_web", lambda question, on_token=None: (received.append(on_token), {"answer": "a", "sources": [], "confidence": 1.0})[1])
    sentinel = lambda d: None
    orchestrator.route_and_execute("what's new", on_token=sentinel)
    assert received[0] is sentinel


def test_document_qa_forwards_on_token(monkeypatch):
    monkeypatch.setattr(orchestrator, "llm", _classifier_returning("document_qa"))
    received = []
    monkeypatch.setattr(
        orchestrator, "ask_document",
        lambda question, on_progress=None, on_token=None: (received.append(on_token), {"answer": "a", "sources": [], "confidence": 1.0})[1],
    )
    sentinel = lambda d: None
    orchestrator.route_and_execute("what does the doc say", on_token=sentinel)
    assert received[0] is sentinel


def test_image_analysis_never_receives_on_token(monkeypatch):
    """image_analysis has no streamable text-generation call -- on_token
    must simply be ignored, never passed through to describe_image."""
    monkeypatch.setattr(orchestrator, "llm", _classifier_returning("image_analysis"))
    calls = []
    monkeypatch.setattr(orchestrator, "describe_image", lambda path, question=None: calls.append((path, question)) or "a description")
    orchestrator.route_and_execute("what is this", uploaded_file_path="fake.png", on_token=lambda d: None)
    assert calls == [("fake.png", "what is this")]


def test_on_token_defaults_to_none_and_never_breaks_existing_callers(monkeypatch):
    """Every pre-existing call site of route_and_execute omits on_token
    entirely -- must behave exactly as before."""
    monkeypatch.setattr(orchestrator, "llm", _classifier_returning("general_chat"))
    received = []
    monkeypatch.setattr(orchestrator, "chat", lambda message, on_token=None: (received.append(on_token), "answer")[1])
    orchestrator.route_and_execute("hello")
    assert received[0] is None
