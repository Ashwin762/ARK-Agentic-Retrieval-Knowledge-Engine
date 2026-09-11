"""
Tests app/memory_store.py's pure disk-I/O logic (session history
save/load round-trips, capping, semantic-facts dedup/capping) plus
extract_semantic_facts()'s defensive JSON parsing with a mocked LLM
(app.memory_store.get_llm is monkeypatched with a fake, same pattern
used in tests/test_orchestrator_parsing.py for doc_mode.get_llm) --
zero real network/API calls.

Every test monkeypatches memory_store's SESSION_DIR / SEMANTIC_FACTS_FILE
module globals to point into pytest's tmp_path, so nothing here touches
the project's real vector_store/ directory.
"""

from app import memory_store


class FakeMsg:
    def __init__(self, content):
        self.content = content


class FakeLLM:
    """A drop-in replacement for a ChatGroq instance that just returns canned text."""

    def __init__(self, response_text):
        self.response_text = response_text

    def invoke(self, messages):
        return FakeMsg(self.response_text)


def _isolate_stores(monkeypatch, tmp_path):
    """Points memory_store's module-level paths at a fresh tmp_path so tests don't touch real data."""
    monkeypatch.setattr(memory_store, "SESSION_DIR", str(tmp_path / "sessions"))
    monkeypatch.setattr(memory_store, "SEMANTIC_FACTS_FILE", str(tmp_path / "semantic_facts.json"))


# ── save_session_history / load_session_history ──────────────────────

def test_session_history_round_trip(monkeypatch, tmp_path):
    _isolate_stores(monkeypatch, tmp_path)
    history = [
        {"role": "user", "content": "hello", "category": "general_chat"},
        {"role": "assistant", "content": "hi there", "category": "general_chat"},
    ]
    memory_store.save_session_history(history, session_id="alice")
    assert memory_store.load_session_history(session_id="alice") == history


def test_load_session_history_with_no_file_returns_empty_list(monkeypatch, tmp_path):
    _isolate_stores(monkeypatch, tmp_path)
    assert memory_store.load_session_history(session_id="nobody") == []


def test_load_session_history_never_raises_on_corrupt_file(monkeypatch, tmp_path):
    _isolate_stores(monkeypatch, tmp_path)
    import os
    os.makedirs(memory_store.SESSION_DIR, exist_ok=True)
    path = os.path.join(memory_store.SESSION_DIR, "broken.json")
    with open(path, "w", encoding="utf-8") as f:
        f.write("{not valid json")
    assert memory_store.load_session_history(session_id="broken") == []


def test_session_history_defaults_isolate_different_session_ids(monkeypatch, tmp_path):
    _isolate_stores(monkeypatch, tmp_path)
    memory_store.save_session_history([{"role": "user", "content": "a", "category": None}], session_id="s1")
    memory_store.save_session_history([{"role": "user", "content": "b", "category": None}], session_id="s2")
    assert memory_store.load_session_history("s1")[0]["content"] == "a"
    assert memory_store.load_session_history("s2")[0]["content"] == "b"


def test_session_history_is_capped_on_save(monkeypatch, tmp_path):
    _isolate_stores(monkeypatch, tmp_path)
    long_history = [{"role": "user", "content": str(i), "category": None} for i in range(500)]
    memory_store.save_session_history(long_history, session_id="default")
    loaded = memory_store.load_session_history(session_id="default")
    assert len(loaded) == memory_store.HISTORY_CAP
    # The cap keeps the most recent entries, not the oldest.
    assert loaded[-1]["content"] == "499"
    assert loaded[0]["content"] == str(500 - memory_store.HISTORY_CAP)


def test_session_id_is_sanitized_against_path_traversal(monkeypatch, tmp_path):
    _isolate_stores(monkeypatch, tmp_path)
    memory_store.save_session_history([{"role": "user", "content": "x", "category": None}],
                                       session_id="../../evil")
    import os
    # Nothing escaped SESSION_DIR -- exactly one file was written, inside it.
    written = os.listdir(memory_store.SESSION_DIR)
    assert len(written) == 1
    assert memory_store.load_session_history(session_id="../../evil")[0]["content"] == "x"


# ── save_semantic_facts / load_semantic_facts / clear_semantic_facts ──

def test_semantic_facts_round_trip(monkeypatch, tmp_path):
    _isolate_stores(monkeypatch, tmp_path)
    memory_store.save_semantic_facts(["user likes concise answers"])
    assert memory_store.load_semantic_facts() == ["user likes concise answers"]


def test_load_semantic_facts_with_no_file_returns_empty_list(monkeypatch, tmp_path):
    _isolate_stores(monkeypatch, tmp_path)
    assert memory_store.load_semantic_facts() == []


def test_save_semantic_facts_is_append_only(monkeypatch, tmp_path):
    _isolate_stores(monkeypatch, tmp_path)
    memory_store.save_semantic_facts(["fact one"])
    memory_store.save_semantic_facts(["fact two"])
    assert memory_store.load_semantic_facts() == ["fact one", "fact two"]


def test_save_semantic_facts_dedupes_case_insensitively(monkeypatch, tmp_path):
    _isolate_stores(monkeypatch, tmp_path)
    memory_store.save_semantic_facts(["User is working on a sales dataset"])
    memory_store.save_semantic_facts(["user is working on a sales dataset", "a brand new fact"])
    assert memory_store.load_semantic_facts() == [
        "User is working on a sales dataset",
        "a brand new fact",
    ]


def test_save_semantic_facts_caps_and_drops_oldest_first(monkeypatch, tmp_path):
    _isolate_stores(monkeypatch, tmp_path)
    for i in range(memory_store.SEMANTIC_FACTS_CAP + 10):
        memory_store.save_semantic_facts([f"fact {i}"])
    facts = memory_store.load_semantic_facts()
    assert len(facts) == memory_store.SEMANTIC_FACTS_CAP
    assert facts[0] == "fact 10"  # the first 10 (oldest) were dropped
    assert facts[-1] == f"fact {memory_store.SEMANTIC_FACTS_CAP + 9}"


def test_save_semantic_facts_with_empty_list_is_a_no_op(monkeypatch, tmp_path):
    _isolate_stores(monkeypatch, tmp_path)
    memory_store.save_semantic_facts(["existing fact"])
    memory_store.save_semantic_facts([])
    assert memory_store.load_semantic_facts() == ["existing fact"]


def test_clear_semantic_facts_wipes_the_store(monkeypatch, tmp_path):
    _isolate_stores(monkeypatch, tmp_path)
    memory_store.save_semantic_facts(["fact to be cleared"])
    memory_store.clear_semantic_facts()
    assert memory_store.load_semantic_facts() == []


# ── extract_semantic_facts (mocked LLM, zero API calls) ───────────────

def test_extract_semantic_facts_parses_clean_json(monkeypatch):
    monkeypatch.setattr(
        memory_store, "get_llm",
        lambda *a, **k: FakeLLM('{"facts": ["user is building a RAG system", "prefers Python"]}'))
    result = memory_store.extract_semantic_facts(
        {"user": "I'm building a RAG system in Python", "assistant": "Great, here's how..."})
    assert result == ["user is building a RAG system", "prefers Python"]


def test_extract_semantic_facts_strips_markdown_json_fence(monkeypatch):
    monkeypatch.setattr(
        memory_store, "get_llm",
        lambda *a, **k: FakeLLM('```json\n{"facts": ["likes dark mode"]}\n```'))
    result = memory_store.extract_semantic_facts({"user": "switch to dark mode", "assistant": "done"})
    assert result == ["likes dark mode"]


def test_extract_semantic_facts_returns_empty_list_for_routine_exchange(monkeypatch):
    monkeypatch.setattr(memory_store, "get_llm", lambda *a, **k: FakeLLM('{"facts": []}'))
    result = memory_store.extract_semantic_facts({"user": "what's 2+2?", "assistant": "4"})
    assert result == []


def test_extract_semantic_facts_degrades_to_empty_list_on_malformed_output(monkeypatch):
    monkeypatch.setattr(memory_store, "get_llm", lambda *a, **k: FakeLLM("not json at all {{{"))
    result = memory_store.extract_semantic_facts({"user": "hello", "assistant": "hi"})
    assert result == []


def test_extract_semantic_facts_caps_at_three(monkeypatch):
    monkeypatch.setattr(
        memory_store, "get_llm",
        lambda *a, **k: FakeLLM('{"facts": ["one", "two", "three", "four", "five"]}'))
    result = memory_store.extract_semantic_facts({"user": "a lot going on", "assistant": "noted"})
    assert result == ["one", "two", "three"]


def test_extract_semantic_facts_with_empty_exchange_skips_the_llm_call(monkeypatch):
    def _should_not_be_called(*a, **k):
        raise AssertionError("get_llm should not be called for an empty exchange")
    monkeypatch.setattr(memory_store, "get_llm", _should_not_be_called)
    result = memory_store.extract_semantic_facts({"user": "", "assistant": ""})
    assert result == []


def test_extract_semantic_facts_with_non_dict_input_returns_empty_list():
    assert memory_store.extract_semantic_facts(None) == []
    assert memory_store.extract_semantic_facts("not a dict") == []
