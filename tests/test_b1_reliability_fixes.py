"""
Branch B1, part A: reliability fixes for bulk-intent planning.

1. An empty or unusable model reply is retried once after a short backoff
   (the retry is a real, counted model call); a second bad reply stops with a
   clear on-screen error and a spoken sentence. Nothing is planned or changed.
2. Rename rules never change a file's extension: a template without {ext}
   gets the original extension from code; a template that would change it is
   rejected with a reason.

Stubbed model only; no network, no Groq.
"""

import json
import os

import pytest

from app import agent_runtime
from app import bulk_intent as bi
from tests.test_file_ops_s3 import FakeBin, fake_bin  # noqa: F401  (fixture)
from tests.test_ledger_r1 import PlanLLM, step  # noqa: F401
from tests.test_preview_r3 import pstack  # noqa: F401  (fixture)
from tests.test_r36_intent import NOW, make
from tests.test_rewind_r2 import stack  # noqa: F401  (fixture)
from tests.test_system_control_s2 import FakeDesk, desk  # noqa: F401  (fixture)

GOAL = "clean up the test folder"
GOOD = {"rules": [{"match": {"extension": ".txt"}, "action": "move", "target": "Text"}]}


class ScriptedLLM:
    """Replies to the organiser prompt from a list, one reply per call."""

    def __init__(self, replies, fallback):
        self.replies, self.calls, self.fallback = list(replies), 0, fallback

    def invoke(self, messages):
        first = messages[-1].content.split("\n", 1)[0]
        if not first.startswith("Request: "):
            return self.fallback.invoke(messages)
        self.calls += 1
        value = self.replies.pop(0)

        class R:
            content = value if isinstance(value, str) else json.dumps(value)
        return R()


@pytest.fixture
def sleeps(monkeypatch):
    calls = []
    monkeypatch.setattr(agent_runtime.time, "sleep", lambda s: calls.append(s))
    return calls


def run(s, replies, folder):
    llm = ScriptedLLM(replies, s["llm"])
    s["runtime"]._llm = llm
    task = s["host"].submit_task(GOAL, context={"folder": str(folder)})
    return task, llm


# ═══ 1. empty / unusable reply: one retry, then a clear stop ════════════
def test_an_empty_reply_is_retried_once_after_a_backoff_and_then_plans(pstack, sleeps):
    folder = make(pstack["work"].parent / "f", {"a.txt": b"1", "b.pdf": b"2"})
    task, llm = run(pstack, ["", GOOD], folder)
    assert task.status.value == "waiting_for_approval", task.error
    assert llm.calls == 2                                     # the retry is a real (counted) call
    assert sleeps == [agent_runtime.INTENT_RETRY_BACKOFF_SECONDS]
    card = pstack["mgr"].get_request(task.pending_approval_id).arguments
    assert [r["tool"] for r in card["steps"]] == ["create_folder", "move_file"]


@pytest.mark.parametrize("second", ["", "   \n ", "no json here", {"rules": [], "x": 1}])
def test_two_bad_replies_stop_with_a_clear_message_and_change_nothing(pstack, sleeps, second):
    folder = make(pstack["work"].parent / "f", {"a.txt": b"1", "b.pdf": b"2"})
    task, llm = run(pstack, ["", second], folder)
    assert task.status.value == "failed" and llm.calls == 2 and len(sleeps) == 1
    if isinstance(second, str) and not second.strip():
        assert "empty reply twice" in task.error and "Nothing was changed" in task.error
        assert task.result.user_message.startswith("I couldn't get a plan for f: the model sent back nothing")
    else:
        assert "rejected twice" in task.error and "nothing was changed" in task.error
        assert "nothing was changed" in task.result.user_message
    assert pstack["mgr"].list_requests(task_id=task.task_id) == []
    assert sorted(p.name for p in folder.iterdir()) == ["a.txt", "b.pdf"]
    assert task.to_dict()["result"]["user_message"] == task.result.user_message   # reaches the API


def test_an_invalid_first_reply_is_retried_too(pstack, sleeps):
    folder = make(pstack["work"].parent / "f", {"a.txt": b"1"})
    task, llm = run(pstack, [{"rules": GOOD["rules"], "files": ["a.txt"]}, GOOD], folder)
    assert task.status.value == "waiting_for_approval" and llm.calls == 2


def test_a_good_first_reply_makes_exactly_one_call_and_no_backoff(pstack, sleeps):
    folder = make(pstack["work"].parent / "f", {"a.txt": b"1"})
    task, llm = run(pstack, [GOOD], folder)
    assert task.status.value == "waiting_for_approval" and llm.calls == 1 and sleeps == []


def test_the_backoff_is_short_and_bounded(monkeypatch):
    monkeypatch.setenv("ARK_INTENT_RETRY_BACKOFF_S", "999")
    assert agent_runtime._intent_retry_backoff() == 10.0
    monkeypatch.setenv("ARK_INTENT_RETRY_BACKOFF_S", "nonsense")
    assert agent_runtime._intent_retry_backoff() == agent_runtime.INTENT_RETRY_BACKOFF_SECONDS


def test_the_assistant_says_the_clear_message():
    from tests.test_assistant_controller import FakeClient, FakeRecorder, FakeSTT, FakeTTS, FakeUI
    from ark.assistant.controller import AssistantController
    from ark.assistant.turn_log import TurnLogger
    import tempfile
    said = "I couldn't get a plan for Downloads: the model sent back nothing, twice. Nothing was changed."
    client = FakeClient(task={"task_id": "t1", "status": "failed", "error": "long text",
                              "result": {"user_message": said}})
    tts = FakeTTS()
    c = AssistantController(client=client, recorder=FakeRecorder(), stt=FakeSTT("clean up my downloads"), tts=tts,
                            ui=FakeUI(), turn_logger=TurnLogger(os.path.join(tempfile.mkdtemp(), "a.jsonl")))
    c.run_turn(lambda: False)
    assert said in tts.spoken


# ═══ 2. renames keep the extension ══════════════════════════════════════
def plan(folder, template, match=None):
    intent = bi.validate_intent({"rules": [{"match": match or {"extension": [".docx", ".txt", ".jpg"]},
                                            "action": "rename", "target": template}]})
    return bi.expand(intent, bi.read_listing(str(folder)), now=NOW)


def names(e):
    return {os.path.basename(s["arguments"]["path"]): s["arguments"]["new_name"] for s in e.steps}


def test_a_template_without_ext_keeps_the_original_extension(tmp_path):
    folder = make(tmp_path / "f", {"report.docx": b"1", "notes.txt": b"2", "IMG.JPG": b"3"})
    assert names(plan(folder, "{stem}-old")) == {"report.docx": "report-old.docx", "notes.txt": "notes-old.txt",
                                                 "IMG.JPG": "IMG-old.JPG"}
    assert names(plan(folder, "file {n}")) == {"IMG.JPG": "file 01.JPG", "notes.txt": "file 02.txt",
                                               "report.docx": "file 03.docx"}


def test_the_groq_run_4_rule_now_works(tmp_path):
    # R3.6 run 4: {"name_pattern": "report-final (1).docx"} -> "report-final-1.docx" was rejected for no {ext}
    folder = make(tmp_path / "f", {"report-final (1).docx": b"1", "report-final.docx": b"2"})
    e = plan(folder, "report-final-1.docx", {"name_pattern": "report-final (1).docx"})
    assert names(e) == {"report-final (1).docx": "report-final-1.docx"}     # same extension, spelled out


def test_a_template_that_would_change_the_extension_is_rejected_with_a_reason(tmp_path):
    folder = make(tmp_path / "f", {"report.docx": b"1"})
    with pytest.raises(bi.IntentError, match=r"rule 1 would change the extension of report.docx from .docx to .pdf"):
        plan(folder, "{stem}.pdf")
    with pytest.raises(bi.IntentError, match="put|change"):
        bi.validate_intent({"rules": [{"match": {"extension": ".docx"}, "action": "rename",
                                       "target": "{stem}{ext}.bak"}]})


def test_a_literal_extension_is_checked_per_file(tmp_path):
    folder = make(tmp_path / "f", {"a.txt": b"1", "b.TXT": b"2", "c.md": b"3"})
    e = plan(folder, "{stem}-v2.txt", {"extension": [".txt"]})
    assert names(e) == {"a.txt": "a-v2.txt", "b.TXT": "b-v2.txt"}     # case-insensitive match keeps the type
    with pytest.raises(bi.IntentError, match="from .md to .txt"):
        plan(folder, "{stem}-v2.txt", {"extension": [".txt", ".md"]})


def test_files_without_an_extension(tmp_path):
    folder = make(tmp_path / "f", {"README": b"1"})
    assert names(plan(folder, "{stem}-old", {"name_pattern": "README"})) == {"README": "README-old"}
    with pytest.raises(bi.IntentError, match=r"from \(none\) to .txt"):
        plan(folder, "{stem}.txt", {"name_pattern": "README"})


def test_template_extension_reading():
    assert bi.template_extension("{stem}{ext}") == "{ext}"
    assert bi.template_extension("{stem}-final.docx") == ".docx"
    assert bi.template_extension("{stem}-old") is None
    assert bi.template_extension("{date}_{stem}") is None
    assert bi.template_extension("report-final-1.docx") == ".docx"


def test_an_extension_changing_rule_stops_the_plan_end_to_end(pstack, sleeps):
    folder = make(pstack["work"].parent / "f", {"a.txt": b"1"})
    bad = {"rules": [{"match": {"extension": ".txt"}, "action": "rename", "target": "{stem}.exe"}]}
    task, llm = run(pstack, [bad], folder)
    assert task.status.value == "failed" and "would change the extension of a.txt from .txt to .exe" in task.error
    assert llm.calls == 1 and sorted(p.name for p in folder.iterdir()) == ["a.txt"]
