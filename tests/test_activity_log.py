"""
Phase 5 item 3: unit tests for app.activity_log -- the bounded local
store, filtering, and clear. Also proves, structurally, that log_entry's
own signature cannot accept raw content (no parameter exists for
arguments/output/email-body/clipboard/screen text).
"""

import inspect

import pytest

from app import activity_log


@pytest.fixture
def isolated_log_path(tmp_path, monkeypatch):
    path = str(tmp_path / "activity_log.json")
    monkeypatch.setattr(activity_log, "LOG_PATH", path)
    return path


def test_log_entry_appends_and_list_entries_returns_newest_first(isolated_log_path):
    activity_log.log_entry(tool_name="calendar_today", capability="calendar.read", risk_level="medium", decision="ask", result_status="awaiting_approval")
    activity_log.log_entry(tool_name="gmail_unread_summary", capability="email.read", risk_level="medium", decision="ask", result_status="awaiting_approval")

    entries = activity_log.list_entries()
    assert len(entries) == 2
    assert entries[0]["tool_name"] == "gmail_unread_summary"
    assert entries[1]["tool_name"] == "calendar_today"


def test_log_entry_never_accepts_raw_content_fields():
    """Structural proof: log_entry's parameter list is exactly the
    enumerated safe metadata fields -- nothing named arguments/output/
    body/content/text/clipboard/screen could ever be passed."""
    sig = inspect.signature(activity_log.log_entry)
    allowed = {"tool_name", "capability", "risk_level", "decision", "human_decision", "result_status", "task_id"}
    assert set(sig.parameters.keys()) == allowed
    forbidden_substrings = ("argument", "output", "body", "content", "clipboard", "screen", "text")
    for name in sig.parameters:
        for bad in forbidden_substrings:
            assert bad not in name.lower(), f"log_entry has a suspicious parameter: {name}"


def test_list_entries_filters_by_tool_name(isolated_log_path):
    activity_log.log_entry(tool_name="a_tool", decision="allow", result_status="executed")
    activity_log.log_entry(tool_name="b_tool", decision="allow", result_status="executed")
    results = activity_log.list_entries(tool_name="a_tool")
    assert len(results) == 1
    assert results[0]["tool_name"] == "a_tool"


def test_list_entries_filters_by_decision_and_result_status(isolated_log_path):
    activity_log.log_entry(tool_name="t1", decision="ask", result_status="awaiting_approval")
    activity_log.log_entry(tool_name="t2", decision="deny", result_status="blocked")
    assert len(activity_log.list_entries(decision="ask")) == 1
    assert len(activity_log.list_entries(result_status="blocked")) == 1


def test_list_entries_respects_limit(isolated_log_path):
    for i in range(5):
        activity_log.log_entry(tool_name=f"t{i}", decision="allow", result_status="executed")
    assert len(activity_log.list_entries(limit=2)) == 2


def test_clear_log_removes_everything(isolated_log_path):
    activity_log.log_entry(tool_name="t1", decision="allow", result_status="executed")
    assert len(activity_log.list_entries()) == 1
    activity_log.clear_log()
    assert activity_log.list_entries() == []


def test_log_is_bounded_to_max_entries(isolated_log_path, monkeypatch):
    monkeypatch.setattr(activity_log, "MAX_ENTRIES", 3)
    for i in range(5):
        activity_log.log_entry(tool_name=f"t{i}", decision="allow", result_status="executed")
    entries = activity_log.list_entries()
    assert len(entries) == 3
    # Newest-first: the most recent 3 of t0..t4 are t4, t3, t2.
    assert [e["tool_name"] for e in entries] == ["t4", "t3", "t2"]


def test_load_returns_empty_list_on_missing_or_corrupt_file(isolated_log_path):
    assert activity_log.list_entries() == []
    with open(isolated_log_path, "w", encoding="utf-8") as f:
        f.write("{not valid json")
    assert activity_log.list_entries() == []
