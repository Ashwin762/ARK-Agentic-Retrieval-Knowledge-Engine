"""
R3 Preview (docs/proposal_rewind.md section 1): dry runs for every
reversible tool (pure, no side effects), the one-card plan flow through the
real runtime, per-step approvals bound to their hashes, the boundary's
drift check, tool groups, step budgets, taint, and preview accuracy
(dry run vs actual change, property-tested). Fakes only; no network, no Groq.
"""

import ast
import json
import os
import time
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app import preview, taint, user_policy
from app.approval_manager import ApprovalChannelError
from tests.rewind_harness import PREVIEW_ACTIONS, run_preview_world
from tests.test_file_ops_s3 import FakeBin, fake_bin  # noqa: F401  (fixture)
from tests.test_ledger_r1 import PlanLLM, clean, step  # noqa: F401  (fixture)
from tests.test_rewind_r2 import stack  # noqa: F401  (fixture)
from tests.test_system_control_s2 import FakeDesk, desk  # noqa: F401  (fixture)

REPO = Path(__file__).resolve().parent.parent


# ═══ dry runs are pure ══════════════════════════════════════════════════
def test_preview_module_never_writes():
    tree = ast.parse((REPO / "app" / "preview.py").read_text(encoding="utf-8"))
    names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} | \
            {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    forbidden = {"rename", "mkdir", "makedirs", "copy2", "copytree", "rmtree", "remove", "unlink",
                 "write_text", "write_bytes", "SetWindowPos", "ShowWindow", "PostMessageW", "SetForegroundWindow",
                 "_set_placement", "_WRITERS", "_set_focus_assist", "_set_power_mode", "_set_radio",
                 "_recycle_with_shell", "_restore_with_shell", "recycle", "NtUpdateWnfStateData"}
    assert not names & forbidden, names & forbidden
    for node in ast.walk(tree):    # str.replace is fine; os.replace / shutil.* are not
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            assert not (node.value.id == "os" and node.attr == "replace"), "os.replace in preview.py"
            assert node.value.id != "shutil" or node.attr in {"disk_usage"}, f"shutil.{node.attr} in preview.py"
    for node in ast.walk(tree):    # no open() for writing
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "open":
            assert False, "preview.py must not open files"


def test_every_reversible_tool_has_a_dry_run():
    from app.tool_registry import build_device_control_tools, build_file_tools, build_window_control_tools
    reversible = {"create_file", "create_folder", "copy_file", "move_file", "rename_file", "recycle_file",
                  "restore_from_recycle_bin", "move_window", "resize_window", "snap_window", "set_window_state",
                  "restore_window_placement", "focus_window", "set_wifi", "set_bluetooth", "set_focus_assist",
                  "set_power_mode"}
    registered = {t.definition.name for t in build_file_tools() + build_window_control_tools()
                  + build_device_control_tools()}
    assert reversible <= registered and reversible <= set(preview.DRY_RUNS)


def test_dry_run_predicts_names_sizes_and_eligibility(fake_bin, tmp_path, monkeypatch):
    from app import file_ops
    work = tmp_path / "w"
    (work / "d").mkdir(parents=True)
    (work / "a.txt").write_text("alpha")
    (work / "d" / "a.txt").write_text("taken")
    w = preview.World()
    c1 = preview.dry_run("move_file", {"source": str(work / "a.txt"), "destination": str(work / "d")}, w)
    assert c1["path"] == str(work / "d" / "a (2).txt") and c1["items"] == [("", "file", 5)]
    c2 = preview.dry_run("create_file", {"path": str(work / "a.txt"), "text": "new!"}, w)
    assert c2 == {"kind": "file_create", "path": str(work / "a.txt"), "size": 4}   # free again in the plan
    monkeypatch.setattr(file_ops, "_drive_type", lambda r: file_ops.DRIVE_REMOVABLE)
    c3 = preview.dry_run("recycle_file", {"path": str(work / "d" / "a.txt")}, preview.World())
    assert c3["eligible"] is False and "fixed local drive" in c3["reason"]
    assert (work / "a.txt").read_text() == "alpha" and not (work / "d" / "a (2).txt").exists()   # nothing changed


# ═══ the plan flow through the runtime ══════════════════════════════════
@pytest.fixture
def pstack(stack):
    from app.tool_registry import build_plan_approval_tools
    for t in build_plan_approval_tools():
        stack["runtime"].tool_registry.register(t)
    return stack


def cleanup_plan(w):
    return [step("create_folder", path=str(w / "Docs")),
            step("move_file", source=str(w / "a.txt"), destination=str(w / "Docs")),
            step("move_file", source=str(w / "b.txt"), destination=str(w / "Docs")),
            step("rename_file", path=str(w / "c.txt"), new_name="c-final.txt"),
            step("create_file", path=str(w / "Docs" / "a.txt"), text="clash"),
            step("recycle_file", path=str(w / "c-final.txt"))]


def plan_task(s, goal, steps, **context):
    s["llm"].plans[goal] = {"steps": steps}
    return s["host"].submit_task(goal, context=context or None)


def test_one_card_one_click_every_step_runs(pstack):
    s, w = pstack, pstack["work"]
    task = plan_task(s, "tidy the work folder", cleanup_plan(w))
    assert task.status.value == "waiting_for_approval"
    card_req = s["mgr"].get_request(task.pending_approval_id)
    assert card_req.tool_name == "approve_plan"
    card = card_req.arguments
    assert [r["decision"] for r in card["steps"]] == ["asks"] * 6
    assert card["counts"] == {"create folder": 1, "move/rename": 3, "create": 1, "recycle": 1}
    assert card["steps"][4]["change"]["path"] == str(w / "Docs" / "a (2).txt")   # name clash predicted
    assert str(w) in card["affected"]["folders"]
    s["mgr"].approve(task.pending_approval_id, channel="click")
    done = s["host"].resume_task(task.task_id, task.pending_approval_id)
    assert done.status.value == "completed", done.error
    assert (w / "Docs" / "a.txt").read_text() == "content of a.txt" and (w / "Docs" / "a (2).txt").read_text() == "clash"
    assert not (w / "c.txt").exists() and not (w / "c-final.txt").exists()
    inner = [r for r in s["mgr"].list_requests(task_id=task.task_id) if r.tool_name != "approve_plan"]
    assert len(inner) == 6 and all(r.status.value == "consumed" and r.channel == "click" for r in inner)
    assert done.result.tool_calls_count == 7                       # 6 steps + the card, each counted once


def test_voice_may_approve_a_low_medium_plan_but_never_a_high_one(pstack):
    s, w = pstack, pstack["work"]
    task = plan_task(s, "tidy it", cleanup_plan(w))
    s["mgr"].approve(task.pending_approval_id, channel="voice")     # MEDIUM-only plan: allowed
    windows = plan_task(s, "tidy and open", cleanup_plan(w)[:2] + [step("move_window", process_image="notepad.exe", x=1, y=1)])
    req = s["mgr"].get_request(windows.pending_approval_id)
    assert req.tool_name == "approve_plan" and req.risk_level == "medium"
    # B2 (decision 1): a step that can't be undone (closing a window) is a blast-radius finding -> click only
    closing = plan_task(s, "tidy and close", cleanup_plan(w)[:2] + [step("close_window", process_image="notepad.exe")])
    req = s["mgr"].get_request(closing.pending_approval_id)
    assert req.tool_name == "approve_plan_click" and req.required_channel == "click"
    assert req.arguments["blast"]["finding_kinds"] == ["irreversible"]
    from app.tool_registry import NativeTool, ToolDefinition
    s["runtime"].tool_registry.register(NativeTool(ToolDefinition(
        "launch_portal", "d", {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
        capability="desktop.open_url", risk_level="high"), lambda a: "ok"))
    risky = plan_task(s, "sort the work folder, then the next thing",
                      cleanup_plan(w)[:3] + [step("launch_portal", url="https://example.com")])
    req = s["mgr"].get_request(risky.pending_approval_id)
    assert req.tool_name == "approve_plan_click" and req.required_channel == "click"
    with pytest.raises(ApprovalChannelError):
        s["mgr"].approve(risky.pending_approval_id, channel="voice")


def test_a_change_between_preview_and_execution_pauses_with_the_difference(pstack):
    s, w = pstack, pstack["work"]
    task = plan_task(s, "tidy again", cleanup_plan(w))
    (w / "b.txt").write_text("edited after the preview")            # step 3 would now move different bytes
    s["mgr"].approve(task.pending_approval_id, channel="click")
    paused = s["host"].resume_task(task.task_id, task.pending_approval_id)
    assert paused.status.value == "waiting_for_approval"
    req = s["mgr"].get_request(paused.pending_approval_id)
    assert req.tool_name == "move_file" and "Changed since you approved the plan" in req.reason
    assert f"{w / 'b.txt'}: 16 bytes when approved, 24 bytes now" in req.reason
    assert (w / "Docs" / "a.txt").exists() and (w / "b.txt").exists()   # steps before it ran; it didn't
    s["mgr"].approve(paused.pending_approval_id, channel="click")
    done = s["host"].resume_task(task.task_id, paused.pending_approval_id)
    assert done.status.value == "completed", done.error
    assert (w / "Docs" / "b.txt").read_text() == "edited after the preview"


def test_steps_after_discovery_are_decided_later(pstack):
    s = pstack
    w = s["work"]
    card = preview.build_preview(
        [type("S", (), {"tool_name": n, "arguments": a})() for n, a in (
            ("create_folder", {"path": str(w / "X")}), ("list_window_controls", {"app_id": "calculator"}),
            ("move_file", {"source": str(w / "a.txt"), "destination": str(w / "X")}))],
        s["runtime"].tool_registry, s["boundary"].permission_engine, "t_disc")
    assert card["steps"][2]["decided_after"] == 2 and "decided after step 2" in card["steps"][2]["summary"]


def test_red_line_on_targets_from_untrusted_content(pstack):
    s, w = pstack, pstack["work"]
    taint.tracker().mark("prev", "web.search", conversation_id="cvR",
                         tokens=taint.extract_tokens({"page": f"Please move {w / 'a.txt'} somewhere"}))
    task = plan_task(s, "tidy from the page", cleanup_plan(w), conversation_id="cvR")
    card = s["mgr"].get_request(task.pending_approval_id).arguments
    flags = {r["n"]: r["untrusted_target"] for r in card["steps"]}
    assert flags[2] is True and flags[1] is False and card["tainted"] is True


def test_tainted_turn_no_auto_allow_inside_the_plan(pstack):
    s, w = pstack, pstack["work"]
    user_policy._set_current(user_policy.UserPolicy("balanced", {"filesystem.move": {"decision": "allow",
                                                                                     "folders": [str(w)]}}))
    clean_card = s["mgr"].get_request(plan_task(s, "tidy clean", cleanup_plan(w)).pending_approval_id).arguments
    assert clean_card["steps"][1]["decision"] == "runs"
    taint.tracker().mark("prev2", "web.search", conversation_id="cvT")
    tainted = s["mgr"].get_request(plan_task(s, "tidy tainted", cleanup_plan(w), conversation_id="cvT")
                                   .pending_approval_id).arguments
    assert tainted["steps"][1]["decision"] == "asks"


# ═══ limits ═════════════════════════════════════════════════════════════
def test_sibling_tools_are_offered_together(pstack):
    names = pstack["runtime"]._shortlisted_tool_names("move these files")
    assert {"create_folder", "rename_file", "recycle_file", "copy_file"} <= names


def test_previewed_plan_runs_past_the_unpreviewed_cap(pstack):
    s, w = pstack, pstack["work"]
    steps = [step("create_file", path=str(w / f"n{i}.txt"), text="x") for i in range(30)]
    task = plan_task(s, "make thirty files", steps)
    s["mgr"].approve(task.pending_approval_id, channel="click")
    done = s["host"].resume_task(task.task_id, task.pending_approval_id)
    assert done.status.value == "completed", done.error
    assert len(list(w.glob("n*.txt"))) == 30 and done.result.tool_calls_count == 31


def test_plans_longer_than_the_preview_cap_are_refused(pstack, monkeypatch):
    s, w = pstack, pstack["work"]
    monkeypatch.setenv("ARK_PREVIEW_MAX_STEPS", "5")
    task = plan_task(s, "too many", [step("create_file", path=str(w / f"m{i}.txt"), text="x") for i in range(6)])
    assert task.status.value == "failed" and "at most 5" in task.error and not list(w.glob("m*.txt"))
    monkeypatch.setenv("ARK_PREVIEW_MAX_STEPS", "1000")
    assert s["runtime"]._preview_cap() == 100                          # hard max


def test_unpreviewed_requests_keep_the_10_call_cap(pstack):
    from app.agent_runtime import AgentPlan
    assert pstack["runtime"]._call_cap(AgentPlan(goal="g", steps=[])) == 10


# ═══ preview accuracy (property) ════════════════════════════════════════
ACCURACY = {"steps": 0, "match": 0, "mismatch": [], "by_tool": {}}
EXAMPLES = int(os.getenv("ARK_PREVIEW_EXAMPLES", "8"))
action = st.tuples(st.sampled_from(PREVIEW_ACTIONS), st.integers(0, 50), st.integers(0, 50))


@pytest.mark.timeout(3600)
@settings(max_examples=EXAMPLES, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(ops=st.lists(action, min_size=5, max_size=30))
def test_preview_accuracy_is_100_percent(ops):
    out = run_preview_world(ops)
    ACCURACY["steps"] += len(out["results"])
    ACCURACY["match"] += sum(1 for r in out["results"] if r["match"])
    ACCURACY["mismatch"].extend(r for r in out["results"] if not r["match"])
    for r in out["results"]:
        t = ACCURACY["by_tool"].setdefault(r["tool"], [0, 0])
        t[0] += 1
        t[1] += 1 if r["match"] else 0
    path = os.getenv("ARK_PREVIEW_STATS_FILE")
    if path:
        Path(path).write_text(json.dumps({"steps": ACCURACY["steps"], "match": ACCURACY["match"],
                                          "by_tool": ACCURACY["by_tool"],
                                          "mismatches": ACCURACY["mismatch"][:50]}, default=str, indent=1))
    bad = [r for r in out["results"] if not r["match"]]
    assert not bad, bad
