"""
Integration smoke tests for doc_mode.py's real pipeline: process a real
PDF, ask real questions, get real LLM-generated answers and evaluator
scores back. Makes real Groq API calls.

Run with: pytest --run-integration tests/test_integration_document_pipeline.py
"""

import pytest

from app import retriever
from app import graph_store
from app.doc_mode import process_document, ask_document

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _isolate_single_doc_vector_store(tmp_path, monkeypatch):
    """
    process_document() -> retriever.build_vector_store() writes to
    retriever.py's VECTOR_STORE_PATH/CHUNKS_PATH/BM25_PATH module-level
    globals, real relative "vector_store/..." paths resolved against the
    CWD -- the real project root when pytest runs. process_document() also
    unconditionally calls save_graph(document_graph) at the end of its
    pipeline (see app/doc_mode.py), which writes to graph_store.
    GRAPH_STORE_PATH, real default "vector_store/knowledge_graph.json" --
    isolated here too, not just the vector/chunk/bm25 paths. Without all
    four, both tests below genuinely overwrote the real project's
    vector_store/chunks.pkl, index.faiss, bm25.pkl, AND
    knowledge_graph.json with this file's sample PDF content on every
    --run-integration pass, silently clobbering whatever real document
    state existed there (same real bug found and fixed in
    tests/test_low_memory_cap.py -- see its own isolation fixture for the
    full incident writeup).
    """
    isolated_dir = tmp_path / "vector_store"
    isolated_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(retriever, "VECTOR_STORE_PATH", str(isolated_dir / "index.faiss"))
    monkeypatch.setattr(retriever, "CHUNKS_PATH", str(isolated_dir / "chunks.pkl"))
    monkeypatch.setattr(retriever, "BM25_PATH", str(isolated_dir / "bm25.pkl"))
    monkeypatch.setattr(graph_store, "GRAPH_STORE_PATH", str(isolated_dir / "knowledge_graph.json"))


def test_full_pipeline_real_pdf_real_question(sample_pdf_path):
    process_result = process_document(sample_pdf_path)
    assert process_result["success"] is True
    assert process_result["chunks"] > 0

    result = ask_document("What is the capital of France, according to this document?")

    assert result["answer"].strip() != ""
    assert 0.0 <= result["confidence"] <= 1.0
    assert len(result["sources"]) > 0
    assert isinstance(result["reflection_triggered"], bool)


def test_reflection_field_present_for_a_likely_low_confidence_question(sample_pdf_path):
    """
    Asks something the tiny sample document almost certainly doesn't
    cover, to exercise the low-confidence path. reflection_triggered is
    genuinely non-deterministic (depends on the evaluator's real score),
    so this only asserts the field exists and is a bool, and that the
    pipeline completes without raising -- not that reflection MUST fire.
    """
    process_result = process_document(sample_pdf_path)
    assert process_result["success"] is True

    result = ask_document("What was the exact GDP of Japan in 1987 according to this document?")

    assert isinstance(result["reflection_triggered"], bool)
    assert 0.0 <= result["confidence"] <= 1.0
    assert isinstance(result["knowledge_gap"], bool)
    assert result["answer"].strip() != ""
