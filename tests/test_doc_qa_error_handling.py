"""
Regression tests for the live, reproduced bug (2026-11-24): a document
Q&A request, approved through the real Agent API against
sample_documents/ark_overview.pdf, failed with
    "Resumed step 1 failed: {'message': '', 'type': 'AssertionError'}"
-- an empty, unreadable error shown directly to the end user.

Root cause, confirmed: no `assert` statement exists anywhere in this
codebase's own product code (app/*.py) -- grepped exhaustively, including
every off-limits safety file (approval_manager.py, execution_boundary.py,
permission_engine.py). This is therefore category (b): an infrastructure/
LLM-output failure (Groq's gpt-oss models occasionally return empty
content, most likely when reasoning consumes the output budget before any
visible answer is written), NOT a safety assertion -- there is no safety
assertion anywhere in this path to weaken, and none here was touched.

Two independent, complementary fixes, both exercised below with a fully
mocked LLM seam (zero real Groq calls, zero network, no quota spent):

1. doc_mode._generate_answer() now retries (bounded,
   ANSWER_GENERATION_MAX_RETRIES attempts) with an explicit, generous
   max_tokens when the model returns empty content, and raises a new,
   always-clearly-messaged EmptyLLMResponseError if every attempt comes
   back empty -- never a silent empty answer, never a bare exception.

2. The two tool handlers that call into doc_mode's document Q&A path
   (build_ask_document_tool, build_discover_and_answer_tool) now catch
   ANY exception from that call and re-raise a ToolInvocationError with
   a guaranteed non-empty, human-readable message -- defense in depth, so
   that even an exception type nobody anticipated can never again reach
   the end user as a bare, empty-message exception. This is tested by
   directly injecting a bare `AssertionError()` (no message) in place of
   a real one -- the exact shape of the originally observed bug -- to
   prove the wrap holds regardless of the triggering exception's type.
"""
import asyncio

import pytest

from app import doc_mode
from app.doc_mode import EmptyLLMResponseError, ANSWER_GENERATION_MAX_RETRIES
from app.tool_registry import (
    ToolRegistry,
    ToolInvocationError,
    build_ask_document_tool,
    build_discover_and_answer_tool,
)


class FakeMsg:
    def __init__(self, content):
        self.content = content


class FakeLLM:
    """Drop-in replacement for a ChatGroq instance returning canned text."""

    def __init__(self, response_text):
        self.response_text = response_text

    def invoke(self, messages):
        return FakeMsg(self.response_text)


class ScriptedLLM:
    """Returns a different canned response on each successive .invoke() call,
    to exercise _generate_answer's retry loop deterministically."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.call_count = 0

    def invoke(self, messages):
        content = self._responses[min(self.call_count, len(self._responses) - 1)]
        self.call_count += 1
        return FakeMsg(content)


# ── doc_mode._generate_answer: bounded retry on empty content ──────────────

def test_generate_answer_retries_once_then_succeeds_on_empty_then_real_content(monkeypatch):
    scripted = ScriptedLLM(["", "ARK uses a retrieval-augmented architecture."])
    monkeypatch.setattr(doc_mode, "get_llm", lambda *a, **k: scripted)

    response = doc_mode._generate_answer("What is ARK's architecture?", "some context")

    assert response.content == "ARK uses a retrieval-augmented architecture."
    assert scripted.call_count == 2


def test_generate_answer_treats_whitespace_only_content_as_empty(monkeypatch):
    scripted = ScriptedLLM(["   \n  ", "A real answer."])
    monkeypatch.setattr(doc_mode, "get_llm", lambda *a, **k: scripted)

    response = doc_mode._generate_answer("question", "context")

    assert response.content == "A real answer."
    assert scripted.call_count == 2


def test_generate_answer_raises_clear_error_when_every_attempt_is_empty(monkeypatch):
    scripted = ScriptedLLM([""] * ANSWER_GENERATION_MAX_RETRIES)
    monkeypatch.setattr(doc_mode, "get_llm", lambda *a, **k: scripted)

    with pytest.raises(EmptyLLMResponseError) as excinfo:
        doc_mode._generate_answer("question", "context")

    # The one hard requirement: never an empty, unreadable message again.
    assert str(excinfo.value).strip() != ""
    assert "empty response" in str(excinfo.value).lower()
    assert scripted.call_count == ANSWER_GENERATION_MAX_RETRIES


def test_generate_answer_passes_explicit_max_tokens_to_get_llm(monkeypatch):
    captured_kwargs = {}

    def fake_get_llm(*args, **kwargs):
        captured_kwargs.update(kwargs)
        return FakeLLM("a non-empty answer")

    monkeypatch.setattr(doc_mode, "get_llm", fake_get_llm)
    doc_mode._generate_answer("question", "context")

    assert captured_kwargs.get("max_tokens") == doc_mode.ANSWER_GENERATION_MAX_TOKENS


# ── Tool handlers: any exception becomes a readable ToolInvocationError ────

def _run(coro):
    return asyncio.run(coro)


def test_ask_document_tool_converts_bare_assertion_error_to_readable_message(monkeypatch):
    """Directly reproduces the originally observed bug's exact shape: a
    bare `assert`-style exception with NO message reaching the tool
    handler. Before the fix, this propagated verbatim (str(e) == ''); now
    it must come out as a ToolInvocationError with a real message."""

    def _raise_bare_assertion(question):
        raise AssertionError()  # deliberately empty, matches the real bug

    monkeypatch.setattr(doc_mode, "ask_document", _raise_bare_assertion)

    registry = ToolRegistry()
    registry.register(build_ask_document_tool())
    tool = registry.get("ask_document")

    with pytest.raises(ToolInvocationError) as excinfo:
        _run(tool.handler({"question": "What is ARK's architecture?"}))

    message = str(excinfo.value)
    assert message.strip() != ""
    assert message != "AssertionError"
    assert "failed unexpectedly" in message


def test_ask_document_tool_surfaces_empty_llm_response_error_message(monkeypatch):
    def _raise_empty_llm(question):
        raise EmptyLLMResponseError(
            "ARK's answer-generation model returned an empty response after 2 attempts."
        )

    monkeypatch.setattr(doc_mode, "ask_document", _raise_empty_llm)

    registry = ToolRegistry()
    registry.register(build_ask_document_tool())
    tool = registry.get("ask_document")

    with pytest.raises(ToolInvocationError) as excinfo:
        _run(tool.handler({"question": "What is ARK's architecture?"}))

    assert "empty response" in str(excinfo.value).lower()


def test_discover_and_answer_tool_converts_bare_assertion_error_to_readable_message(monkeypatch):
    import app.tool_registry as tool_registry_module

    monkeypatch.setattr(
        tool_registry_module, "_select_relevant_files",
        lambda goal, candidates: [candidates[0]],
    )

    def _fake_process_document(path):
        return {"success": True, "message": "ok", "chunks": 1, "characters": 100}

    def _raise_bare_assertion(goal):
        raise AssertionError()

    monkeypatch.setattr(doc_mode, "process_document", _fake_process_document)
    monkeypatch.setattr(doc_mode, "ask_document", _raise_bare_assertion)

    import app.watched_dirs_config as watched_dirs_config
    monkeypatch.setattr(
        watched_dirs_config, "load_watched_dirs",
        lambda: [{"path": "sample_documents", "label": "Sample documents", "added_at": ""}],
    )

    import os
    monkeypatch.setattr(os, "listdir", lambda p: ["ark_overview.pdf"])
    monkeypatch.setattr(os.path, "isfile", lambda p: True)

    registry = ToolRegistry()
    registry.register(build_discover_and_answer_tool())
    tool = registry.get("discover_and_answer")

    with pytest.raises(ToolInvocationError) as excinfo:
        _run(tool.handler({"goal": "What is ARK's architecture, according to the overview document?"}))

    message = str(excinfo.value)
    assert message.strip() != ""
    assert message != "AssertionError"
    assert "failed unexpectedly" in message
