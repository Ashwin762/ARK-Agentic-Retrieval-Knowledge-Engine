"""
R2 Rewind (docs/proposal_rewind.md section 3): planning in code, the
dependency rule, one card confirmed by a click, one approval per inverse
step, the full permission check of every inverse, the rewind lock, the
per-action report, ledger grouping, one redo, and that the planner can
never start a rewind. Fakes only; no network, no Groq.
"""

import json
import os
import threading
import time

import pytest

from app import activity_log, ledger, rewind, undo_journal, user_policy
from app.approval_manager import ApprovalChannelError
from tests.test_file_ops_s3 import FakeBin, fake_bin  # noqa: F401  (fixture)
from tests.test_ledger_r1 import PlanLLM, clean, step, submit  # noqa: F401  (fixture)
from tests.test_system_control_s2 import FakeDesk, desk  # noqa: F401  (fixture)


@pytest.fixture
def stack(fake_bin, desk, tmp_path, monkeypatch):
    from app import system_settings as ss
    from app.agent_runtime import AgentLimits, AgentRuntime
    from app.approval_manager import ApprovalManager
    from app.execution_boundary import ExecutionBoundary
    from app.local_agent import HostConfig, LocalAgentHost
    from app.permission_engine import PermissionEngine, PermissionPolicy
    from app.tool_registry import (ToolRegistry, build_device_control_tools, build_file_tools, build_rewind_tools,
                                   build_undo_action_tool, build_window_control_tools)
    state = {"focus_assist": "off"}
    monkeypatch.setattr(ss, "_READERS", {**ss._READERS, "focus_assist": lambda: state["focus_assist"]})
    monkeypatch.setattr(ss, "_WRITERS", {**ss._WRITERS, "focus_assist": lambda v: state.__setitem__("focus_assist", v)})
    reg = ToolRegistry()
    for t in (build_file_tools() + build_window_control_tools() + build_device_control_tools()
              + [build_undo_action_tool()] + build_rewind_tools()):
        reg.register(t)
    mgr = ApprovalManager()
    engine = PermissionEngine(PermissionPolicy.default(), approval_manager=mgr, user_policy=user_policy.decide_for_engine)
    boundary = ExecutionBoundary(reg, engine, approval_manager=mgr)
    rewind.configure(boundary, mgr)
    llm = PlanLLM()
    runtime = AgentRuntime(boundary, reg, llm=llm, approval_manager=mgr, limits=AgentLimits(max_replans=0))
    host = LocalAgentHost(runtime, config=HostConfig(), approval_manager=mgr)
    host.start()
    work = tmp_path / "work"
    (work / "sub").mkdir(parents=True)
    for name in ("a.txt", "b.txt", "c.txt"):
        (work / name).write_text(f"content of {name}", encoding="utf-8")
    yield {"host": host, "mgr": mgr, "llm": llm, "work": work, "desk": desk, "state": state, "runtime": runtime,
           "boundary": boundary, "fake_bin": fake_bin}
    rewind.configure(None, None)


def say(s, goal, **context):
    """A user utterance through the host (local intents only, no planner)."""
    return s["host"].submit_task(goal, context=context or None)


def confirm(s, task, channel="click"):
    s["mgr"].approve(task.pending_approval_id, channel=channel)
    return s["host"].resume_task(task.task_id, task.pending_approval_id)


def session(s):
    """Seven reversible actions in one request window."""
    w = s["work"]
    submit(s, "move window", [step("move_window", process_image="notepad.exe", x=5, y=6)])
    submit(s, "focus on", [step("set_focus_assist", mode="priority")])
    submit(s, "move a", [step("move_file", source=str(w / "a.txt"), destination=str(w / "sub"))])
    submit(s, "rename a", [step("rename_file", path=str(w / "sub" / "a.txt"), new_name="a2.txt")])
    submit(s, "recycle b", [step("recycle_file", path=str(w / "b.txt"))])
    submit(s, "new file", [step("create_file", path=str(w / "new.txt"), text="made by ARK")])
    submit(s, "copy c", [step("copy_file", source=str(w / "c.txt"), destination=str(w / "sub"))])


def snapshot(root):
    out = {}
    for base, dirs, files in os.walk(root):
        rel = os.path.relpath(base, root)
        out[rel + os.sep] = "dir"
        for f in files:
            p = os.path.join(base, f)
            out[os.path.join(rel, f)] = open(p, "rb").read()
    return out


# ═══ the full flow ══════════════════════════════════════════════════════
def test_rewind_since_restores_everything_after_one_click(stack):
    s, w = stack, stack["work"]
    start_files, start_rect = snapshot(w), list(s["desk"].win[101]["rect"])
    t0 = time.time() - 1
    session(s)
    task = say(s, f"undo everything since @{int(t0)}")
    assert task.status.value == "waiting_for_approval"
    req = s["mgr"].get_request(task.pending_approval_id)
    assert req.tool_name == "run_rewind" and req.risk_level == "critical" and req.required_channel == "click"
    assert len(req.arguments["restore"]) == 7 and req.arguments["skip"] == []
    with pytest.raises(ApprovalChannelError):                 # a spoken yes never confirms a rewind
        s["mgr"].approve(task.pending_approval_id, channel="voice")
    done = confirm(s, task)
    assert done.status.value == "completed", done.error
    report = done.result.observations[-1].output
    assert report["counts"]["restored"] == 7 and report["counts"]["wrong-restore"] == 0
    assert snapshot(w) == start_files
    assert s["desk"].win[101]["rect"] == start_rect and s["state"]["focus_assist"] == "off"


def test_one_approval_per_inverse_step_bound_to_its_hash(stack):
    s = stack
    t0 = time.time() - 1
    session(s)
    task = say(s, f"undo everything since @{int(t0)}")
    plan_id = s["mgr"].get_request(task.pending_approval_id).arguments["plan_id"]
    confirm(s, task)
    rewind_task = f"rewind_{plan_id}"
    inner = [r for r in s["mgr"].list_requests() if r.task_id == rewind_task]
    # MEDIUM inverses (move back, recycle the copy/created file, restore) ask -> one approval each;
    # LOW ones (window placement, focus assist) just happen under Balanced
    assert sorted(r.tool_name for r in inner) == sorted(["move_file", "move_file", "restore_from_recycle_bin",
                                                         "recycle_file", "recycle_file"])
    assert all(r.status.value == "consumed" and r.channel == "click" for r in inner)


def test_inverse_gets_the_full_permission_check(stack):
    s, w = stack, stack["work"]
    t0 = time.time() - 1
    submit(s, "move a", [step("move_file", source=str(w / "a.txt"), destination=str(w / "sub"))])
    submit(s, "focus on", [step("set_focus_assist", mode="priority")])
    user_policy._set_current(user_policy.UserPolicy("balanced", {"filesystem.move": {"decision": "deny"}}))
    done = confirm(s, say(s, f"undo everything since @{int(t0)}"))
    results = {r["summary"]: r for r in done.result.observations[-1].output["results"]}
    moved = next(r for k, r in results.items() if k.startswith("Moved"))
    assert moved["result"] == "failed" and "turned off" in moved["reason"]
    assert (w / "sub" / "a.txt").exists() and s["state"]["focus_assist"] == "off"


# ═══ change detection and the dependency rule ═══════════════════════════
def test_changed_target_and_older_actions_on_it_are_skipped(stack):
    s, w = stack, stack["work"]
    t0 = time.time() - 1
    submit(s, "move a", [step("move_file", source=str(w / "a.txt"), destination=str(w / "sub"))])
    submit(s, "rename a", [step("rename_file", path=str(w / "sub" / "a.txt"), new_name="a2.txt")])
    submit(s, "move c", [step("move_file", source=str(w / "c.txt"), destination=str(w / "sub"))])
    (w / "sub" / "a2.txt").write_text("the user edited this", encoding="utf-8")
    task = say(s, f"undo everything since @{int(t0)}")
    card = s["mgr"].get_request(task.pending_approval_id).arguments
    assert len(card["restore"]) == 1 and len(card["skip"]) == 2
    done = confirm(s, task)
    by = {r["summary"]: r["result"] for r in done.result.observations[-1].output["results"]}
    assert by["Renamed a.txt"] == "skipped-changed" and by["Moved a.txt"] == "skipped-dependent"
    assert by["Moved c.txt"] == "restored"
    assert (w / "sub" / "a2.txt").read_text() == "the user edited this" and (w / "c.txt").exists()


def test_dependency_rule_covers_paths_inside_a_folder():
    a = ("path", "c:\\work\\sub")
    assert rewind.related(a, ("path", "c:\\work\\sub\\x.txt")) and rewind.related(("path", "c:\\work\\sub\\x.txt"), a)
    assert not rewind.related(a, ("path", "c:\\work\\sub2")) and not rewind.related(a, ("window", "1"))


def test_irreversible_actions_are_listed_by_name(stack):
    s, w = stack, stack["work"]
    t0 = time.time() - 1
    submit(s, "move a", [step("move_file", source=str(w / "a.txt"), destination=str(w / "sub"))])
    submit(s, "close it", [step("close_window", process_image="notepad.exe")])
    task = say(s, f"undo everything since @{int(t0)}")
    assert s["mgr"].get_request(task.pending_approval_id).arguments["cannot_undo"] == ["close window"]


# ═══ selectors and voice ═════════════════════════════════════════════════
def test_that_request_and_this_conversation(stack):
    s, w = stack, stack["work"]
    submit(s, "move a", [step("move_file", source=str(w / "a.txt"), destination=str(w / "sub"))], conversation_id="cv1")
    submit(s, "move b", [step("move_file", source=str(w / "b.txt"), destination=str(w / "sub"))], conversation_id="cv2")
    req = say(s, "undo what you did in that request")
    assert s["mgr"].get_request(req.pending_approval_id).arguments["restore"] == ["Moved b.txt"]
    conv = say(s, "undo everything in this conversation", conversation_id="cv1")
    assert s["mgr"].get_request(conv.pending_approval_id).arguments["restore"] == ["Moved a.txt"]
    none = say(s, "undo everything in this conversation")
    assert "don't know which conversation" in none.result.observations[-1].output["message"]


def test_routine_selector_names_an_automation(stack):
    # demo automation: routines exist now (app.automations); an unknown name plans nothing
    task = say(stack, "undo the morning routine")
    assert task.status.value == "completed"
    assert task.result.observations[-1].output["message"] == \
        "There's no automation called \u2018morning\u2019, so I didn't plan a rewind."


def test_voice_phrases():
    from app.local_intents import match_local_intent as m
    assert m("Undo everything since 3 pm").arguments == {"scope": "since", "since": "3 pm"}
    assert m("undo what you did in that request").arguments == {"scope": "request"}
    assert m("undo everything in this conversation").arguments == {"scope": "conversation"}
    assert m("undo that").tool_name == "undo_action"           # one action, as before
    assert m("redo the rewind").arguments == {"scope": "redo"}


def test_the_planner_can_never_start_a_rewind(stack):
    s = stack
    s["llm"].plans["please tidy up"] = {"steps": [step("plan_rewind", scope="since", since="an hour ago")]}
    t = s["host"].submit_task("please tidy up")
    assert t.status.value != "waiting_for_approval"
    assert all(o.tool_name != "plan_rewind" or o.metadata.get("status") == "shortlist_blocked"
               for o in t.result.observations)
    s["llm"].plans["run it"] = {"steps": [step("run_rewind", plan_id="rw_x", restore=[], skip=[], cannot_undo=[])]}
    t = s["host"].submit_task("run it")
    assert t.result.observations[0].metadata.get("status") == "shortlist_blocked"
    listed = s["runtime"]._format_available_tools_for_prompt()
    assert "plan_rewind" not in listed and "run_rewind" not in listed


def test_a_card_that_doesnt_match_the_plan_is_refused(stack):
    s, w = stack, stack["work"]
    t0 = time.time() - 1
    submit(s, "move a", [step("move_file", source=str(w / "a.txt"), destination=str(w / "sub"))])
    plan = rewind.build_plan({"scope": "since", "since": t0})
    forged = dict(rewind.card(plan), restore=["something else"])
    out = s["boundary"].registry.get("run_rewind").handler(forged)
    assert "isn't the rewind you were shown" in out["message"] and (w / "sub" / "a.txt").exists()


# ═══ lock, report, ledger group, redo ════════════════════════════════════
def test_other_actions_wait_while_a_rewind_runs(stack):
    s = stack
    with rewind._cond:
        rewind._active["rewind_id"] = "rwd_test"
    done = []
    worker = threading.Thread(target=lambda: done.append(s["boundary"].execute("get_device_status", {}, context={})))
    worker.start()
    time.sleep(0.4)
    assert done == []                                          # queued
    with rewind._cond:
        rewind._active["rewind_id"] = None
        rewind._cond.notify_all()
    worker.join(5)
    assert done and done[0].success


def test_assistant_says_rewinding_one_moment():
    from tests.test_assistant_controller import FakeClient, make
    import tempfile
    from pathlib import Path
    client = FakeClient()
    client.rewind_active = lambda: True
    c, tts, ui, _ = make(client, "what time is it", tmp_path=Path(tempfile.mkdtemp()))
    c.run_turn(lambda: False)
    assert tts.spoken[0] == "Rewinding, one moment."


def test_ledger_groups_a_rewind_and_it_can_be_redone_once(stack):
    s, w = stack, stack["work"]
    t0 = time.time() - 1
    submit(s, "move a", [step("move_file", source=str(w / "a.txt"), destination=str(w / "sub"))])
    submit(s, "rename c", [step("rename_file", path=str(w / "c.txt"), new_name="c2.txt")])
    done = confirm(s, say(s, f"undo everything since @{int(t0)}"))
    rid = done.result.observations[-1].output["rewind_id"]
    group = [r for r in ledger.timeline() if r.get("rewind_id") == rid]
    assert {r["tool_name"] for r in group} == {"move_file"} and len(group) == 2
    redo = confirm(s, say(s, "redo the rewind"))
    assert redo.result.observations[-1].output["counts"]["restored"] == 2
    assert (w / "sub" / "a.txt").exists() and (w / "c2.txt").exists()
    again = say(s, f"redo the rewind {rid}")
    assert "already redone" in again.result.observations[-1].output["message"]


def test_report_wording():
    msg = rewind._report({"restored": 5, "skipped-changed": 1, "skipped-dependent": 2, "failed": 0,
                          "wrong-restore": 0, "irreversible": 1}, 8)
    assert msg.startswith("Put back 5 of 8.") and "can't be undone" in msg and msg.endswith("Details are on screen.")
