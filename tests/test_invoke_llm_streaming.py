"""
Deterministic (mocked LLM, zero real Groq calls) tests of
app.model_gateway.invoke_llm -- the single call site chat/web_mode/
doc_mode's streaming uses.
"""

import app.model_gateway as mg


class _FakeChunk:
    def __init__(self, content):
        self.content = content


class _FakeStreamingLLM:
    """A fake BaseChatModel: .invoke() returns one fixed response,
    .stream() yields scripted chunks (some empty, to prove those are
    skipped rather than passed to on_token or counted in the result)."""
    def __init__(self, chunks, invoke_content="UNUSED_IF_STREAMED"):
        self._chunks = chunks
        self._invoke_content = invoke_content
        self.invoke_called = False
        self.stream_called = False

    def invoke(self, messages):
        self.invoke_called = True
        class _Resp:
            content = self._invoke_content
        return _Resp()

    def stream(self, messages):
        self.stream_called = True
        for c in self._chunks:
            yield _FakeChunk(c)


def test_invoke_llm_without_on_token_calls_invoke_not_stream():
    llm = _FakeStreamingLLM(chunks=["should", " not", " be used"], invoke_content="real answer")
    result = mg.invoke_llm(llm, messages=[])
    assert result.content == "real answer"
    assert llm.invoke_called is True
    assert llm.stream_called is False


def test_invoke_llm_with_on_token_streams_and_accumulates():
    llm = _FakeStreamingLLM(chunks=["Hello", ", ", "world", "."])
    deltas = []
    result = mg.invoke_llm(llm, messages=[], on_token=deltas.append)
    assert deltas == ["Hello", ", ", "world", "."]
    assert result.content == "Hello, world."
    assert llm.stream_called is True
    assert llm.invoke_called is False


def test_invoke_llm_skips_empty_chunks():
    llm = _FakeStreamingLLM(chunks=["A", "", None, "B"])
    deltas = []
    result = mg.invoke_llm(llm, messages=[], on_token=deltas.append)
    assert deltas == ["A", "B"]
    assert result.content == "AB"


def test_invoke_llm_never_raises_if_on_token_callback_throws():
    llm = _FakeStreamingLLM(chunks=["A", "B"])
    def _broken(delta):
        raise RuntimeError("boom")
    result = mg.invoke_llm(llm, messages=[], on_token=_broken)
    assert result.content == "AB"
