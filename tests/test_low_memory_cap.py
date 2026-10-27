"""
Real tests for ARK_LOW_MEMORY_MODE's document-size safety cap
(app/embedder.py's LOW_MEMORY_MAX_CHUNKS, enforced in
app/doc_mode.py's process_document() and
app/multi_doc_store.py's process_document_indexed()).

The cap gate itself (LOW_MEMORY_MODE / LOW_MEMORY_MAX_CHUNKS) is
monkeypatched directly on the two modules that enforce it -- `from app.
embedder import LOW_MEMORY_MODE` binds a NEW name in each importing
module's namespace, not a live alias, so patching app.embedder.
LOW_MEMORY_MODE would not affect doc_mode/multi_doc_store's already-bound
copies; patching each module's own bound name is what actually exercises
their real enforcement code. This keeps the test fast and independent of
whether fastembed is installed (it doesn't need to be -- the real
fastembed swap itself was already verified separately, with a real
ARK_LOW_MEMORY_MODE env var and real fastembed encoding; this test is
about the cap logic, not the embedding engine).

Real LLM calls in process_document()'s graph-building step are avoided by
monkeypatching knowledge_graph.llm to a canned FakeLLM (same established
pattern as tests/test_orchestrator_parsing.py) -- keeps this a fast,
deterministic, zero-API-cost test, not an integration test.
"""

import pytest

from app import doc_mode
from app import multi_doc_store
from app import knowledge_graph
from app import retriever
from app import graph_store
from tests.conftest import make_minimal_pdf


class FakeMsg:
    def __init__(self, content):
        self.content = content


class FakeLLM:
    """Same pattern as tests/test_orchestrator_parsing.py -- returns an
    empty-but-valid entity/relation extraction so build_graph()/
    build_citation_graph() complete without ever making a real API call."""

    def invoke(self, messages):
        return FakeMsg('{"entities": [], "relations": []}')


def _pdf_with_word_count(tmp_path, filename: str, word_count: int) -> str:
    """
    Builds a real, on-disk PDF (via tests/conftest.py's make_minimal_pdf)
    containing exactly `word_count` real words, split across enough lines
    to stay readable -- so chunk_text() (500-word window, 50-word overlap)
    produces a real, predictable chunk count from real extracted text,
    not a synthetic proxy.
    """
    words = (["filler"] * word_count)
    line_size = 20
    lines = [" ".join(words[i:i + line_size]) for i in range(0, len(words), line_size)]
    pdf_bytes = make_minimal_pdf(lines)
    path = tmp_path / filename
    path.write_bytes(pdf_bytes)
    return str(path)


@pytest.fixture(autouse=True)
def _fake_graph_llm(monkeypatch):
    monkeypatch.setattr(knowledge_graph, "llm", FakeLLM())


@pytest.fixture(autouse=True)
def _isolate_single_doc_vector_store(tmp_path, monkeypatch):
    """
    REAL BUG FIXED HERE: app.doc_mode.process_document() ->
    app.retriever.build_vector_store() writes to retriever.py's
    VECTOR_STORE_PATH/CHUNKS_PATH/BM25_PATH module-level globals, which
    default to real, relative "vector_store/..." paths -- resolved
    against the CURRENT WORKING DIRECTORY, which is the real project
    root when pytest runs normally, NOT tmp_path. Before this fixture
    existed, test_under_cap_processes_normally_in_low_memory_mode and
    test_cap_is_inert_when_low_memory_mode_is_off (both of which call
    the real process_document() with synthetic "filler"-word PDFs)
    genuinely overwrote the real project's vector_store/chunks.pkl,
    index.faiss, and bm25.pkl with placeholder test data -- silently
    corrupting whatever real document state existed there. Confirmed via
    a real production bug this caused (ask_document() returning "no
    sufficient information" for a real question because its data source
    was 20 chunks of literal "filler" text left behind by this test
    suite). Autouse, applies to every test in this file -- the single-
    document global store is process-wide state and any test here could
    touch it, not just the two known to right now.

    SECOND, RELATED GAP CLOSED HERE TOO: the first version of this fixture
    isolated only the vector/chunks/bm25 paths. process_document() also
    unconditionally calls save_graph(document_graph) at the end of its
    pipeline (see app/doc_mode.py) -- even with _fake_graph_llm's empty-
    graph FakeLLM above, that's still a REAL write, to graph_store.
    GRAPH_STORE_PATH, real default "vector_store/knowledge_graph.json".
    That path was still unisolated and genuinely kept overwriting the
    real project's knowledge_graph.json with an empty graph on every fast-
    suite run, confirmed by finding it reappear after the first fix.
    """
    # build_vector_store() also has its own separate, hardcoded
    # os.makedirs("vector_store", exist_ok=True) -- NOT derived from the
    # path constants above, so it wouldn't create tmp_path's version.
    # Harmless no-op against the real project's already-existing
    # vector_store/ dir; pre-creating this one is what actually matters.
    isolated_dir = tmp_path / "vector_store"
    isolated_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(retriever, "VECTOR_STORE_PATH", str(isolated_dir / "index.faiss"))
    monkeypatch.setattr(retriever, "CHUNKS_PATH", str(isolated_dir / "chunks.pkl"))
    monkeypatch.setattr(retriever, "BM25_PATH", str(isolated_dir / "bm25.pkl"))
    monkeypatch.setattr(graph_store, "GRAPH_STORE_PATH", str(isolated_dir / "knowledge_graph.json"))


# ── app.doc_mode.process_document() -- single-document path ────────────

def test_under_cap_processes_normally_in_low_memory_mode(tmp_path, monkeypatch):
    """A document at exactly the cap (not over it) must process normally --
    the cap must not be off-by-one and reject documents AT the limit."""
    monkeypatch.setattr(doc_mode, "LOW_MEMORY_MODE", True)
    monkeypatch.setattr(doc_mode, "LOW_MEMORY_MAX_CHUNKS", 10)

    # 4300 words -> exactly 10 real chunks via the real chunk_text()
    # (500-word window, 50-word overlap) + load_pdf()'s real extraction
    # (verified empirically, not derived from an untested formula: PDF
    # text extraction adds a couple of words from its own "[Page N]"
    # marker, which a pure word-count formula misses).
    pdf_path = _pdf_with_word_count(tmp_path, "under_cap.pdf", 4300)

    result = doc_mode.process_document(pdf_path)

    assert result["success"] is True
    assert result["chunks"] == 10


def test_over_cap_is_rejected_with_a_clear_message_not_a_crash(tmp_path, monkeypatch):
    monkeypatch.setattr(doc_mode, "LOW_MEMORY_MODE", True)
    monkeypatch.setattr(doc_mode, "LOW_MEMORY_MAX_CHUNKS", 10)

    # 8800 words -> exactly 20 real chunks (verified empirically), comfortably over the 10-chunk cap.
    pdf_path = _pdf_with_word_count(tmp_path, "over_cap.pdf", 8800)

    result = doc_mode.process_document(pdf_path)

    assert result["success"] is False
    assert "10" in result["message"]  # the actual configured limit
    assert "20" in result["message"]  # the actual chunk count of this document
    assert "low-memory" in result["message"].lower() or "low memory" in result["message"].lower()
    # Real, legible rejection, not a mysterious crash: process_document()
    # returned a normal dict rather than raising -- reaching this
    # assertion at all is itself part of the proof.


def test_cap_is_inert_when_low_memory_mode_is_off(tmp_path, monkeypatch):
    """Same oversized document, but LOW_MEMORY_MODE off (the real default)
    -- must process normally, proving the cap is genuinely opt-in and
    doesn't regress default-mode document processing at all."""
    monkeypatch.setattr(doc_mode, "LOW_MEMORY_MODE", False)

    pdf_path = _pdf_with_word_count(tmp_path, "over_cap_default_mode.pdf", 8800)

    result = doc_mode.process_document(pdf_path)

    assert result["success"] is True
    assert result["chunks"] == 20


# ── app.multi_doc_store.process_document_indexed() -- multi-document path ─

def test_multi_doc_under_cap_processes_normally(tmp_path, monkeypatch):
    monkeypatch.setattr(multi_doc_store, "LOW_MEMORY_MODE", True)
    monkeypatch.setattr(multi_doc_store, "LOW_MEMORY_MAX_CHUNKS", 10)
    monkeypatch.setattr(multi_doc_store, "DOCUMENTS_DIR", str(tmp_path / "documents"))
    monkeypatch.setattr(multi_doc_store, "REGISTRY_PATH", str(tmp_path / "documents_registry.json"))

    pdf_path = _pdf_with_word_count(tmp_path, "multidoc_under_cap.pdf", 4300)

    result = multi_doc_store.process_document_indexed(pdf_path)

    assert result["success"] is True
    assert result["chunks"] == 10


def test_multi_doc_over_cap_is_rejected_with_a_clear_message(tmp_path, monkeypatch):
    monkeypatch.setattr(multi_doc_store, "LOW_MEMORY_MODE", True)
    monkeypatch.setattr(multi_doc_store, "LOW_MEMORY_MAX_CHUNKS", 10)
    monkeypatch.setattr(multi_doc_store, "DOCUMENTS_DIR", str(tmp_path / "documents"))
    monkeypatch.setattr(multi_doc_store, "REGISTRY_PATH", str(tmp_path / "documents_registry.json"))

    pdf_path = _pdf_with_word_count(tmp_path, "multidoc_over_cap.pdf", 8800)

    result = multi_doc_store.process_document_indexed(pdf_path)

    assert result["success"] is False
    assert "10" in result["message"]
    assert "20" in result["message"]
    # Rejected documents must not be registered as processed.
    assert multi_doc_store.list_processed_documents() == []


# ── ARK_SKIP_KNOWLEDGE_GRAPH -- zero graph LLM calls when set ──────────────

def _spy(calls_list):
    def _fn(*a, **k):
        calls_list.append((a, k))
        raise AssertionError("build_graph/build_citation_graph must NOT be called when SKIP_KNOWLEDGE_GRAPH is set")
    return _fn


def test_skip_knowledge_graph_flag_prevents_all_graph_calls_single_doc(tmp_path, monkeypatch):
    """With the flag set, process_document() must never call build_graph()
    or build_citation_graph() at all -- not call-and-ignore, never called."""
    monkeypatch.setattr(doc_mode, "SKIP_KNOWLEDGE_GRAPH", True)
    calls = []
    monkeypatch.setattr(doc_mode, "build_graph", _spy(calls))
    monkeypatch.setattr(doc_mode, "build_citation_graph", _spy(calls))

    pdf_path = _pdf_with_word_count(tmp_path, "skip_graph.pdf", 1000)
    result = doc_mode.process_document(pdf_path)

    assert result["success"] is True
    assert calls == []
    assert doc_mode.get_document_graph() is None


def test_knowledge_graph_still_builds_by_default_single_doc(tmp_path, monkeypatch):
    """SKIP_KNOWLEDGE_GRAPH defaults OFF -- graph construction must still
    run exactly as before unless explicitly set."""
    monkeypatch.setattr(doc_mode, "SKIP_KNOWLEDGE_GRAPH", False)
    graph_calls = []
    citation_calls = []
    real_build_graph = doc_mode.build_graph
    real_build_citation_graph = doc_mode.build_citation_graph
    monkeypatch.setattr(doc_mode, "build_graph", lambda chunks: (graph_calls.append(1), real_build_graph(chunks))[1])
    monkeypatch.setattr(doc_mode, "build_citation_graph", lambda chunks: (citation_calls.append(1), real_build_citation_graph(chunks))[1])

    pdf_path = _pdf_with_word_count(tmp_path, "graph_builds_by_default.pdf", 1000)
    result = doc_mode.process_document(pdf_path)

    assert result["success"] is True
    assert graph_calls == [1]
    assert citation_calls == [1]


def test_skip_knowledge_graph_flag_prevents_all_graph_calls_multi_doc(tmp_path, monkeypatch):
    monkeypatch.setattr(multi_doc_store, "SKIP_KNOWLEDGE_GRAPH", True)
    monkeypatch.setattr(multi_doc_store, "DOCUMENTS_DIR", str(tmp_path / "documents"))
    monkeypatch.setattr(multi_doc_store, "REGISTRY_PATH", str(tmp_path / "documents_registry.json"))
    calls = []
    monkeypatch.setattr(multi_doc_store, "build_graph", _spy(calls))
    monkeypatch.setattr(multi_doc_store, "build_citation_graph", _spy(calls))

    pdf_path = _pdf_with_word_count(tmp_path, "skip_graph_multidoc.pdf", 1000)
    result = multi_doc_store.process_document_indexed(pdf_path)

    assert result["success"] is True
    assert calls == []
