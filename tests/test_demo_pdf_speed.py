"""
Demo voice, Part 1: the PDF question answers sooner without weakening the
evidence check. The knowledge graph (an optional query-expansion aid) is built
in the background on the window's path; memory facts are extracted after the
reply; the citation names the page the answer comes from; the attached-file
request streams its real stages. Fakes only; no network, no Groq.
"""

import threading
import time

import pytest

from app import doc_mode, graph_store, knowledge_graph, retriever
from tests.test_low_memory_cap import FakeLLM, _pdf_with_word_count

CHUNK = ("[Page 1] Welcome to the handbook. Office hours are nine to five. "
         "[Page 2] Money and invoices. Supplier invoices are paid within 30 days of receipt. "
         "[Page 3] Travel. Book trains two weeks ahead.")


@pytest.mark.parametrize("answer, pages", [
    ("Supplier invoices are paid within 30 days of receipt.", [2]),
    ("Book your trains two weeks ahead.", [3]),
    ("According to the handbook [Page 2], invoices are paid in 30 days.", [2]),
    ("Office hours are nine to five.", [1]),
    ("I don't know.", [1, 2, 3]),                       # nothing matches: every page, never a guess
])
def test_the_citation_names_the_page_the_answer_comes_from(answer, pages):
    assert doc_mode.answer_pages(CHUNK, answer) == pages


def test_single_page_and_unmarked_chunks():
    assert doc_mode.answer_pages("[Page 4] only one page here", "anything") == [4]
    assert doc_mode.answer_pages("no page markers", "anything") == []


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    d = tmp_path / "vector_store"
    d.mkdir()
    monkeypatch.setattr(retriever, "VECTOR_STORE_PATH", str(d / "index.faiss"))
    monkeypatch.setattr(retriever, "CHUNKS_PATH", str(d / "chunks.pkl"))
    monkeypatch.setattr(retriever, "BM25_PATH", str(d / "bm25.pkl"))
    monkeypatch.setattr(graph_store, "GRAPH_STORE_PATH", str(d / "knowledge_graph.json"))
    monkeypatch.setattr(knowledge_graph, "llm", FakeLLM())
    monkeypatch.setattr(doc_mode, "SKIP_KNOWLEDGE_GRAPH", False)
    return tmp_path


def test_background_graph_does_not_block_and_lands_later(isolated, monkeypatch):
    gate = threading.Event()
    real = doc_mode.build_graph

    def slow(chunks):
        gate.wait(5)
        return real(chunks)
    monkeypatch.setattr(doc_mode, "build_graph", slow)
    pdf = _pdf_with_word_count(isolated, "a.pdf", 300)
    t = time.time()
    assert doc_mode.process_document(pdf, graph_in_background=True)["success"]
    assert time.time() - t < 4                               # didn't wait for the graph
    assert doc_mode.get_document_graph() is None             # no graph yet (never the previous doc's)
    gate.set()
    for _ in range(100):
        if doc_mode.get_document_graph() is not None:
            break
        time.sleep(0.05)
    assert doc_mode.get_document_graph() is not None


def test_an_older_documents_graph_never_replaces_a_newer_one(isolated, monkeypatch):
    gate = threading.Event()
    real = doc_mode.build_graph
    monkeypatch.setattr(doc_mode, "build_graph", lambda chunks: (gate.wait(5), real(chunks))[1])
    first = _pdf_with_word_count(isolated, "first.pdf", 300)
    doc_mode.process_document(first, graph_in_background=True)
    monkeypatch.setattr(doc_mode, "build_graph", real)
    monkeypatch.setattr(doc_mode, "SKIP_KNOWLEDGE_GRAPH", True)
    doc_mode.process_document(_pdf_with_word_count(isolated, "second.pdf", 300))
    gate.set()
    time.sleep(0.4)
    assert doc_mode.get_document_graph() is None             # the first doc's late graph was dropped


def test_the_library_default_still_builds_the_graph_in_line(isolated):
    doc_mode.process_document(_pdf_with_word_count(isolated, "c.pdf", 300))
    assert doc_mode.get_document_graph() is not None


def test_the_window_path_uses_the_background_graph_and_keeps_the_checks():
    import inspect
    from app import orchestrator
    src = inspect.getsource(orchestrator)
    assert "process_document(uploaded_file_path, graph_in_background=True)" in src
    ask = inspect.getsource(doc_mode.ask_document)
    assert "evaluate_answer(" in ask and "REFLECTION_CONFIDENCE_THRESHOLD" in ask   # evidence check unchanged


def test_memory_facts_are_extracted_after_the_reply(monkeypatch):
    from api import ark_adapter
    gate = threading.Event()
    seen = []

    def slow_facts(turn):
        gate.wait(5)
        seen.append(turn)
        return []
    monkeypatch.setattr(ark_adapter, "extract_semantic_facts", slow_facts)
    monkeypatch.setattr(ark_adapter, "save_trace", lambda **k: None, raising=False)
    monkeypatch.setattr(ark_adapter, "log_query", lambda **k: None, raising=False)
    a = ark_adapter.ARKEngineAdapter()
    t = time.time()
    out = a._format_and_persist_result(routed={"category": "general_chat", "result": "hello"}, trace_events=[],
                                       message="hi", trace_id="t1", trace_start=time.time())
    assert time.time() - t < 2 and out["message"] == "hello"
    gate.set()
    for _ in range(100):
        if seen:
            break
        time.sleep(0.02)
    assert seen and seen[0]["assistant"] == "hello"


def test_the_upload_stream_route_streams_real_stages(monkeypatch):
    from fastapi.testclient import TestClient
    import api.main as m

    def fake_stream(message, conversation_history=None, uploaded_file_path=None):
        assert uploaded_file_path.endswith("note.pdf") and ".." not in uploaded_file_path
        yield 'event: progress\ndata: {"stage": "Processing Document", "detail": "", "elapsed": 0.1}\n\n'
        yield 'event: complete\ndata: {"success": true, "message": "ok"}\n\n'
    monkeypatch.setattr(m.adapter, "chat_stream", fake_stream)
    client = TestClient(m.app)
    r = client.post("/api/v1/chat/upload/stream", data={"message": "q"},
                    files={"file": ("../../note.pdf", b"%PDF-1.4", "application/pdf")})
    assert r.status_code == 200 and "Processing Document" in r.text and "event: complete" in r.text


def test_document_answers_skip_memory_extraction(monkeypatch):
    from api import ark_adapter
    seen = []
    monkeypatch.setattr(ark_adapter, "extract_semantic_facts", lambda turn: seen.append(turn) or [])
    monkeypatch.setattr(ark_adapter, "save_trace", lambda **k: None, raising=False)
    monkeypatch.setattr(ark_adapter, "log_query", lambda **k: None, raising=False)
    a = ark_adapter.ARKEngineAdapter()
    a._format_and_persist_result(routed={"category": "document_qa", "result": {"answer": "30 days", "sources": []}},
                                 trace_events=[], message="q", trace_id="t2", trace_start=time.time())
    time.sleep(0.2)
    assert seen == []


def test_the_snippet_is_the_cited_pages_text():
    snip = doc_mode.cited_snippet(CHUNK, "Supplier invoices are paid within 30 days.")
    assert snip.startswith("[Page 2] Money and invoices") and "Office hours" not in snip
    assert doc_mode.cited_snippet(CHUNK, "I don't know.").startswith("[Page 1]")
