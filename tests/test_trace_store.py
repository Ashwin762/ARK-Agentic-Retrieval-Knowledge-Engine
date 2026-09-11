"""
Tests app/trace_store.py's pure disk-I/O logic: save/load round-trips,
listing order, the 200-trace cap (oldest deleted first, by creation
time not filename), and missing/corrupt trace handling. No API calls.

Every test monkeypatches trace_store's TRACES_DIR module global to
point into pytest's tmp_path, so nothing here touches the project's
real vector_store/traces/.
"""

import json
import os
import time

from app import trace_store


def _isolate_store(monkeypatch, tmp_path):
    monkeypatch.setattr(trace_store, "TRACES_DIR", str(tmp_path / "traces"))


# ── save_trace / load_trace ────────────────────────────────────────

def test_save_and_load_trace_round_trip(monkeypatch, tmp_path):
    _isolate_store(monkeypatch, tmp_path)
    events = [
        {"stage": "Routing", "detail": "document_qa", "elapsed": 0.1},
        {"stage": "Done", "detail": "document_qa", "elapsed": 1.2},
    ]
    final_result = {"answer": "The capital is Paris.", "confidence": 0.9, "sources": ["chunk 1"]}

    trace_store.save_trace("trace_test_1", "document_qa", "What is the capital?", events, final_result)
    loaded = trace_store.load_trace("trace_test_1")

    assert loaded is not None
    assert loaded["trace_id"] == "trace_test_1"
    assert loaded["category"] == "document_qa"
    assert loaded["query"] == "What is the capital?"
    assert loaded["events"] == events
    assert loaded["final_result"] == final_result
    assert "timestamp" in loaded and "created_at" in loaded


def test_save_trace_normalizes_non_dict_final_result(monkeypatch, tmp_path):
    _isolate_store(monkeypatch, tmp_path)
    trace_store.save_trace("trace_str", "general_chat", "hi", [], "Hello there!")
    loaded = trace_store.load_trace("trace_str")
    assert loaded["final_result"] == {"answer": "Hello there!"}


def test_load_trace_with_missing_id_returns_none_cleanly(monkeypatch, tmp_path):
    _isolate_store(monkeypatch, tmp_path)
    assert trace_store.load_trace("does_not_exist") is None


def test_load_trace_never_raises_on_corrupt_file(monkeypatch, tmp_path):
    _isolate_store(monkeypatch, tmp_path)
    os.makedirs(trace_store.TRACES_DIR, exist_ok=True)
    path = os.path.join(trace_store.TRACES_DIR, "broken.json")
    with open(path, "w", encoding="utf-8") as f:
        f.write("{not valid json")
    assert trace_store.load_trace("broken") is None


def test_trace_id_is_sanitized_against_path_traversal(monkeypatch, tmp_path):
    _isolate_store(monkeypatch, tmp_path)
    trace_store.save_trace("../../evil", "general_chat", "hi", [], {"answer": "hi"})
    written = os.listdir(trace_store.TRACES_DIR)
    assert len(written) == 1
    assert trace_store.load_trace("../../evil")["query"] == "hi"


# ── list_traces ─────────────────────────────────────────────────────

def test_list_traces_with_no_traces_returns_empty_list(monkeypatch, tmp_path):
    _isolate_store(monkeypatch, tmp_path)
    assert trace_store.list_traces() == []


def test_list_traces_sorted_newest_first(monkeypatch, tmp_path):
    _isolate_store(monkeypatch, tmp_path)
    for i in range(3):
        trace_store.save_trace(f"trace_{i}", "general_chat", f"question {i}", [], {"answer": "ok"})
        time.sleep(0.01)  # ensure distinct created_at ordering

    summaries = trace_store.list_traces()
    assert [s["trace_id"] for s in summaries] == ["trace_2", "trace_1", "trace_0"]


def test_list_traces_respects_limit(monkeypatch, tmp_path):
    _isolate_store(monkeypatch, tmp_path)
    for i in range(5):
        trace_store.save_trace(f"trace_{i}", "general_chat", "q", [], {"answer": "ok"})
        time.sleep(0.01)

    summaries = trace_store.list_traces(limit=2)
    assert len(summaries) == 2
    assert [s["trace_id"] for s in summaries] == ["trace_4", "trace_3"]


def test_list_traces_includes_confidence_and_truncated_query_preview(monkeypatch, tmp_path):
    _isolate_store(monkeypatch, tmp_path)
    long_query = "x" * 100
    trace_store.save_trace("trace_conf", "document_qa", long_query, [], {"answer": "a", "confidence": 0.42})

    summary = trace_store.list_traces()[0]
    assert summary["confidence"] == 0.42
    assert summary["query_preview"] == "x" * 60 + "..."
    assert summary["category"] == "document_qa"


def test_list_traces_skips_corrupt_files(monkeypatch, tmp_path):
    _isolate_store(monkeypatch, tmp_path)
    trace_store.save_trace("trace_good", "general_chat", "q", [], {"answer": "ok"})
    os.makedirs(trace_store.TRACES_DIR, exist_ok=True)
    with open(os.path.join(trace_store.TRACES_DIR, "corrupt.json"), "w", encoding="utf-8") as f:
        f.write("not json")

    summaries = trace_store.list_traces()
    assert len(summaries) == 1
    assert summaries[0]["trace_id"] == "trace_good"


# ── cap / cleanup ────────────────────────────────────────────────────

def test_save_trace_enforces_cap_dropping_oldest_first(monkeypatch, tmp_path):
    _isolate_store(monkeypatch, tmp_path)
    monkeypatch.setattr(trace_store, "MAX_STORED_TRACES", 5)

    for i in range(8):
        trace_store.save_trace(f"trace_{i}", "general_chat", "q", [], {"answer": "ok"})
        time.sleep(0.01)

    remaining = {f[: -len(".json")] for f in os.listdir(trace_store.TRACES_DIR)}
    assert len(remaining) == 5
    # The 3 oldest (trace_0, trace_1, trace_2) were dropped; the 5 newest survive.
    assert remaining == {"trace_3", "trace_4", "trace_5", "trace_6", "trace_7"}


def test_cap_uses_creation_time_not_filename(monkeypatch, tmp_path):
    """
    Deliberately save a trace whose id would sort alphabetically before
    the others despite being written last, to confirm the cap logic
    reads each file's embedded created_at rather than trusting the
    filename/directory-listing order.
    """
    _isolate_store(monkeypatch, tmp_path)
    monkeypatch.setattr(trace_store, "MAX_STORED_TRACES", 2)

    trace_store.save_trace("trace_b_first", "general_chat", "q", [], {"answer": "ok"})
    time.sleep(0.01)
    trace_store.save_trace("trace_a_second", "general_chat", "q", [], {"answer": "ok"})
    time.sleep(0.01)
    trace_store.save_trace("trace_c_third", "general_chat", "q", [], {"answer": "ok"})

    remaining = {f[: -len(".json")] for f in os.listdir(trace_store.TRACES_DIR)}
    # trace_b_first was created first -> dropped, even though "trace_a_second"
    # sorts alphabetically before it.
    assert remaining == {"trace_a_second", "trace_c_third"}
