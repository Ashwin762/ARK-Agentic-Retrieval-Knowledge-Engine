"""
Tests app/source_explorer.py against synthetic retriever/graph state --
no API calls. Confirms:
- chunk listing/full-text reads work against retriever.stored_chunks
- out-of-range chunk index is handled cleanly (never raises)
- get_entities_for_chunk()'s honest "tracked" vs "not tracked" behavior
  (see app/source_explorer.py's module docstring for what step 3 of
  this task actually found in knowledge_graph.py before this was built).
"""

import networkx as nx

from app import retriever, source_explorer, graph_store


def _isolate_graph_store(monkeypatch, tmp_path):
    monkeypatch.setattr(graph_store, "GRAPH_STORE_PATH", str(tmp_path / "test_graph.json"))


def _set_chunks(monkeypatch, chunks):
    monkeypatch.setattr(retriever, "stored_chunks", chunks)


# ── get_document_chunks ─────────────────────────────────────────────

def test_get_document_chunks_returns_index_preview_and_char_count(monkeypatch):
    _set_chunks(monkeypatch, ["short chunk", "x" * 300])

    chunks = source_explorer.get_document_chunks()

    assert chunks[0] == {"index": 0, "preview": "short chunk", "char_count": 11}
    assert chunks[1]["index"] == 1
    assert chunks[1]["char_count"] == 300
    assert chunks[1]["preview"].endswith("...")
    assert len(chunks[1]["preview"]) == source_explorer.PREVIEW_LENGTH + 3  # + "..."


def test_get_document_chunks_with_no_chunks_returns_empty_list(monkeypatch):
    _set_chunks(monkeypatch, [])
    monkeypatch.setattr(retriever, "load_vector_store", lambda: False)
    assert source_explorer.get_document_chunks() == []


def test_get_document_chunks_preview_shorter_than_limit_is_not_truncated(monkeypatch):
    _set_chunks(monkeypatch, ["a" * 10])
    chunks = source_explorer.get_document_chunks()
    assert chunks[0]["preview"] == "a" * 10
    assert not chunks[0]["preview"].endswith("...")


# ── get_chunk_full_text ──────────────────────────────────────────────

def test_get_chunk_full_text_returns_full_content(monkeypatch):
    _set_chunks(monkeypatch, ["first chunk full text", "second chunk full text"])
    assert source_explorer.get_chunk_full_text(1) == "second chunk full text"


def test_get_chunk_full_text_out_of_range_returns_clean_message(monkeypatch):
    _set_chunks(monkeypatch, ["only one chunk"])
    result = source_explorer.get_chunk_full_text(5)
    assert "No chunk at index 5" in result
    assert "1 chunk(s)" in result


def test_get_chunk_full_text_negative_index_returns_clean_message(monkeypatch):
    _set_chunks(monkeypatch, ["only one chunk"])
    result = source_explorer.get_chunk_full_text(-1)
    assert "No chunk at index -1" in result


def test_get_chunk_full_text_with_no_chunks_loaded_returns_clean_message(monkeypatch):
    _set_chunks(monkeypatch, [])
    monkeypatch.setattr(retriever, "load_vector_store", lambda: False)
    result = source_explorer.get_chunk_full_text(0)
    assert "No chunk at index 0" in result
    assert "0 chunk(s)" in result


# ── get_entities_for_chunk ───────────────────────────────────────────

def test_get_entities_for_chunk_with_no_graph_reports_not_tracked(monkeypatch, tmp_path):
    _isolate_graph_store(monkeypatch, tmp_path)
    result = source_explorer.get_entities_for_chunk(0)
    assert result == {"tracked": False, "entities": [], "reason": "No knowledge graph is currently loaded."}


def test_get_entities_for_chunk_with_legacy_graph_reports_not_tracked(monkeypatch, tmp_path):
    """A graph built before chunk_indices existed -- nodes with zero attributes."""
    _isolate_graph_store(monkeypatch, tmp_path)
    g = nx.Graph()
    g.add_node("LegacyEntity")
    g.add_node("AnotherLegacyEntity")
    graph_store.save_graph(g)

    result = source_explorer.get_entities_for_chunk(0)

    assert result["tracked"] is False
    assert result["entities"] == []
    assert "before chunk-level provenance was tracked" in result["reason"]


def test_get_entities_for_chunk_with_real_provenance_returns_matching_entities(monkeypatch, tmp_path):
    _isolate_graph_store(monkeypatch, tmp_path)
    g = nx.Graph()
    g.add_node("Python", chunk_indices=[0, 1])
    g.add_node("Django", chunk_indices=[1])
    g.add_node("Flask", chunk_indices=[2])
    graph_store.save_graph(g)

    assert source_explorer.get_entities_for_chunk(0) == {"tracked": True, "entities": ["Python"], "reason": ""}
    assert source_explorer.get_entities_for_chunk(1) == {
        "tracked": True, "entities": ["Django", "Python"], "reason": ""
    }
    assert source_explorer.get_entities_for_chunk(2) == {"tracked": True, "entities": ["Flask"], "reason": ""}


def test_get_entities_for_chunk_tracked_but_genuinely_empty_for_that_index(monkeypatch, tmp_path):
    """
    A real, tracked graph where chunk 99 legitimately has no entities --
    must be distinguishable from the "not tracked at all" case above.
    """
    _isolate_graph_store(monkeypatch, tmp_path)
    g = nx.Graph()
    g.add_node("Python", chunk_indices=[0])
    graph_store.save_graph(g)

    result = source_explorer.get_entities_for_chunk(99)
    assert result == {"tracked": True, "entities": [], "reason": ""}
