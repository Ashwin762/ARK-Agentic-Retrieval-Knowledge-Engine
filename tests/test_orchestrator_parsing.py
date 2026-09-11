"""
Tests the defensive JSON-parsing behavior shared (as duplicated inline
logic, not a common helper) across orchestrator._classify_request,
doc_mode._plan_sub_questions, and doc_mode._classify_query_type: strip
markdown code fences, parse JSON, and fall back gracefully on anything
malformed or unrecognized.

None of these three functions separate "call the LLM" from "parse the
response" into independently-testable pieces — the parsing is inline
right after the real `llm.invoke(...)` call. Rather than refactor
production code to extract a shared parser, each module's LLM seam
is monkeypatched with a tiny fake that returns canned text, and the
real function is called end-to-end. This exercises the actual
production parsing code with zero real network/API calls.

orchestrator._classify_request still calls a module-level `llm` object
directly, so that seam is still patched as `orchestrator.llm`.
doc_mode._plan_sub_questions/_classify_query_type route through
app.model_gateway.get_llm(task_type) instead (see app/model_gateway.py),
so their seam is patched as `doc_mode.get_llm` -- the name `doc_mode`
imported into its own namespace via `from app.model_gateway import
get_llm` -- with a fake that ignores task_type/text_length and always
returns the canned FakeLLM.
"""

from app import orchestrator
from app import doc_mode


class FakeMsg:
    def __init__(self, content):
        self.content = content


class FakeLLM:
    """A drop-in replacement for a ChatGroq instance that just returns canned text."""

    def __init__(self, response_text):
        self.response_text = response_text

    def invoke(self, messages):
        return FakeMsg(self.response_text)


# ── orchestrator._classify_request ───────────────────────────────────

def test_classify_request_parses_clean_json(monkeypatch):
    monkeypatch.setattr(orchestrator, "llm",
                         FakeLLM('{"category": "web_search", "reason": "needs live info"}'))
    result = orchestrator._classify_request("what's the latest news?")
    assert result == {"category": "web_search", "reason": "needs live info"}


def test_classify_request_strips_markdown_json_fence(monkeypatch):
    monkeypatch.setattr(orchestrator, "llm",
                         FakeLLM('```json\n{"category": "image_analysis", "reason": "has an image"}\n```'))
    result = orchestrator._classify_request("what's in this picture?", uploaded_file_path="photo.png")
    assert result == {"category": "image_analysis", "reason": "has an image"}


def test_classify_request_falls_back_to_general_chat_on_garbage(monkeypatch):
    monkeypatch.setattr(orchestrator, "llm", FakeLLM("this is not json at all {{{"))
    result = orchestrator._classify_request("hello there")
    assert result["category"] == "general_chat"
    assert "Classification failed" in result["reason"]


def test_classify_request_falls_back_on_unrecognized_category(monkeypatch):
    monkeypatch.setattr(orchestrator, "llm",
                         FakeLLM('{"category": "not_a_real_category", "reason": "oops"}'))
    result = orchestrator._classify_request("hello there")
    assert result["category"] == "general_chat"
    assert "Unrecognized category" in result["reason"]


# ── doc_mode._plan_sub_questions ─────────────────────────────────────

def test_plan_sub_questions_parses_clean_json(monkeypatch):
    monkeypatch.setattr(doc_mode, "get_llm",
                         lambda *a, **k: FakeLLM('{"sub_questions": ["What is X?", "What is Y?"]}'))
    result = doc_mode._plan_sub_questions("Compare X and Y")
    assert result == ["What is X?", "What is Y?"]


def test_plan_sub_questions_strips_markdown_json_fence(monkeypatch):
    monkeypatch.setattr(doc_mode, "get_llm",
                         lambda *a, **k: FakeLLM('```json\n{"sub_questions": ["Just one?"]}\n```'))
    result = doc_mode._plan_sub_questions("Just one?")
    assert result == ["Just one?"]


def test_plan_sub_questions_falls_back_to_original_question_on_garbage(monkeypatch):
    monkeypatch.setattr(doc_mode, "get_llm", lambda *a, **k: FakeLLM("nonsense, not json"))
    result = doc_mode._plan_sub_questions("What is the conclusion?")
    assert result == ["What is the conclusion?"]


def test_plan_sub_questions_falls_back_when_field_is_empty(monkeypatch):
    monkeypatch.setattr(doc_mode, "get_llm", lambda *a, **k: FakeLLM('{"sub_questions": []}'))
    result = doc_mode._plan_sub_questions("What is the conclusion?")
    assert result == ["What is the conclusion?"]


# ── doc_mode._classify_query_type ────────────────────────────────────

def test_classify_query_type_parses_clean_json(monkeypatch):
    monkeypatch.setattr(doc_mode, "get_llm", lambda *a, **k: FakeLLM('{"type": "comparative"}'))
    result = doc_mode._classify_query_type("How does X compare to Y?")
    assert result == {"type": "comparative", "candidate_pool": 20, "final_k": 8}


def test_classify_query_type_strips_markdown_json_fence(monkeypatch):
    monkeypatch.setattr(doc_mode, "get_llm", lambda *a, **k: FakeLLM('```json\n{"type": "exploratory"}\n```'))
    result = doc_mode._classify_query_type("Tell me broadly about this")
    assert result == {"type": "exploratory", "candidate_pool": 15, "final_k": 6}


def test_classify_query_type_falls_back_to_default_on_garbage(monkeypatch):
    monkeypatch.setattr(doc_mode, "get_llm", lambda *a, **k: FakeLLM("garbage{{{"))
    result = doc_mode._classify_query_type("What is X?")
    assert result == doc_mode.DEFAULT_ROUTING


def test_classify_query_type_falls_back_to_default_on_unrecognized_type(monkeypatch):
    monkeypatch.setattr(doc_mode, "get_llm", lambda *a, **k: FakeLLM('{"type": "not_a_real_type"}'))
    result = doc_mode._classify_query_type("What is X?")
    assert result == doc_mode.DEFAULT_ROUTING
