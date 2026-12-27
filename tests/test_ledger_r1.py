"""
R1 Ledger (docs/proposal_rewind.md sections 2 and 7): audit log <-> undo
journal join, journal metadata, retention setting and migration, hash
chains, the window-only ledger API, and the Undo button's flow.

Fakes only (temp folders, a fake Recycle Bin, a fake desktop). No network,
no Groq, no real ~/.ark.
"""

import ast
import json
import os
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import activity_log, file_ops, ledger, undo_journal, user_policy
from app.agent_runtime import AgentLimits, AgentRuntime
from app.approval_manager import ApprovalManager
from app.execution_boundary import ExecutionBoundary
from app.permission_engine import PermissionEngine, PermissionPolicy
from app.tool_registry import ToolRegistry
from tests.test_file_ops_s3 import FakeBin, fake_bin  # noqa: F401  (fixture)
from tests.test_system_control_s2 import FakeDesk, desk  # noqa: F401  (fixture)

REPO = Path(__file__).resolve().parent.parent
WINDOW = {"X-ARK-Settings": "1", "Origin": "http://127.0.0.1:5173"}
SECRET = "SECRET-CONTENT-7f3a"


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setenv("ARK_UNDO_JOURNAL", str(tmp_path / "undo.json"))
    monkeypatch.setenv("ARK_SETTINGS_FILE", str(tmp_path / "settings.json"))
    before = user_policy.current()
    user_policy._set_current(user_policy.UserPolicy("balanced"))
    yield
    user_policy._set_current(before)


class PlanLLM:
    def __init__(self):
        self.plans = {}

    def invoke(self, messages):
        goal = messages[-1].content.split("\n", 1)[0][len("Goal: "):]

        class R:
            content = json.dumps(self.plans.get(goal, {"steps": []}))
        return R()


def step(tool, **args):
    return {"step_id": tool, "description": tool, "tool_name": tool, "arguments": args, "expected_outcome": "ok"}


@pytest.fixture
def stack(fake_bin, desk, tmp_path):
    from app.local_agent import HostConfig, LocalAgentHost
    from app.tool_registry import build_file_tools, build_undo_action_tool, build_window_control_tools
    reg = ToolRegistry()
    for t in build_file_tools() + build_window_control_tools() + [build_undo_action_tool()]:
        reg.register(t)
    mgr = ApprovalManager()
    engine = PermissionEngine(PermissionPolicy.default(), approval_manager=mgr, user_policy=user_policy.decide_for_engine)
    boundary = ExecutionBoundary(reg, engine, approval_manager=mgr)
    llm = PlanLLM()
    runtime = AgentRuntime(boundary, reg, llm=llm, approval_manager=mgr, limits=AgentLimits(max_replans=0))
    host = LocalAgentHost(runtime, config=HostConfig(), approval_manager=mgr)
    host.start()
    work = tmp_path / "work"
    (work / "sub").mkdir(parents=True)
    (work / "a.txt").write_text(SECRET, encoding="utf-8")
    from api import settings_api
    settings_api.attach_host(host)
    from app.agent_communication import create_agent_api_router
    app = FastAPI()
    app.include_router(settings_api.router)
    app.include_router(create_agent_api_router(host))
    return {"host": host, "mgr": mgr, "llm": llm, "work": work, "desk": desk, "client": TestClient(app),
            "runtime": runtime}


def submit(s, goal, plan, **context):
    """Runs a task through the host like the agent API does; approves each
    pending step with a click and resumes, until it finishes."""
    s["llm"].plans[goal] = {"steps": plan}
    task = s["host"].submit_task(goal, context=context or None)
    for _ in range(10):
        if task.status.value != "waiting_for_approval":
            break
        s["mgr"].approve(task.pending_approval_id, channel="click")
        task = s["host"].resume_task(task.task_id, task.pending_approval_id)
    return task


# ═══ audit log carries undo_id; journal carries metadata ════════════════
def test_runtime_writes_undo_id_target_kind_and_task_into_the_audit_log(stack):
    w = stack["work"]
    task = submit(stack, "move it", [step("move_file", source=str(w / "a.txt"), destination=str(w / "sub"))])
    assert task.status.value == "completed"
    row = next(e for e in activity_log.list_entries() if e["tool_name"] == "move_file" and e["result_status"] == "executed")
    assert row["undo_id"] and row["target_kind"] == "file" and row["task_id"] == task.task_id
    assert str(w) not in json.dumps(activity_log.list_entries())          # no paths in the audit log
    entry = undo_journal.get(row["undo_id"])
    assert entry["task_id"] == task.task_id and entry["origin"] == "agent"


def test_journal_records_origin_routine_and_conversation(stack):
    w = stack["work"]
    submit(stack, "rename it", [step("rename_file", path=str(w / "a.txt"), new_name="b.txt")],
           origin="window", conversation_id="conv-1", routine_id="morning")
    entry = undo_journal.get()
    assert (entry["origin"], entry["conversation_id"], entry["routine_id"]) == ("window", "conv-1", "morning")
    assert entry["task_id"]


# ═══ retention setting and migration ═══════════════════════════════════
def test_retention_defaults_to_14_days_and_is_validated():
    from app import app_settings
    assert undo_journal.retention_days() == 14
    for bad in (0, 91, True, "7", None):
        with pytest.raises(app_settings.SettingsError):
            app_settings.set_undo_retention_days(bad)
    app_settings.set_undo_retention_days(30)
    assert undo_journal.retention_days() == 30
    assert "undo_retention_days" not in app_settings.load_app_settings()     # the app settings key set is unchanged


def test_migration_adds_fields_and_applies_retention(tmp_path):
    from app import app_settings
    now = time.time()
    legacy = [{"undo_id": "undo_aaaaaaaaaaaaaaaa", "tool_name": "move_file", "capability": "filesystem.move",
               "summary": "old", "inverse": None, "check": {"kind": "none"}, "created_at": now - 10 * 86400},
              {"undo_id": "undo_bbbbbbbbbbbbbbbb", "tool_name": "move_file", "capability": "filesystem.move",
               "summary": "recent", "inverse": None, "check": {"kind": "none"}, "created_at": now - 3600}]
    Path(os.environ["ARK_UNDO_JOURNAL"]).write_text(json.dumps(legacy))
    assert undo_journal.migrate() == {"migrated": True, "dropped": 0}         # 14 days keeps both
    entries = undo_journal._load()
    assert all(e["task_id"] is None and e["origin"] is None for e in entries)
    assert undo_journal.verify_chain()["intact"]                             # legacy entries: no hash, skipped
    app_settings.set_undo_retention_days(7)
    assert undo_journal.migrate()["dropped"] == 1
    assert [e["summary"] for e in undo_journal._load()] == ["recent"]


def test_size_caps(monkeypatch):
    monkeypatch.setattr(undo_journal, "MAX_ENTRIES", 3)
    for i in range(5):
        undo_journal.record("move_file", "filesystem.move", {"i": i}, {"summary": f"s{i}", "inverse": None})
    assert [e["summary"] for e in undo_journal._load()] == ["s2", "s3", "s4"]
    monkeypatch.setattr(undo_journal, "MAX_BYTES", 2000)
    for i in range(5, 15):
        undo_journal.record("move_file", "filesystem.move", {"i": i}, {"summary": "x" * 300, "inverse": None})
    assert Path(os.environ["ARK_UNDO_JOURNAL"]).stat().st_size <= 2000


# ═══ hash chains ═══════════════════════════════════════════════════════
def test_journal_chain_detects_edits_but_not_undo_bookkeeping(stack):
    w = stack["work"]
    submit(stack, "move it", [step("move_file", source=str(w / "a.txt"), destination=str(w / "sub"))])
    submit(stack, "rename it", [step("rename_file", path=str(w / "sub" / "a.txt"), new_name="c.txt")])
    assert undo_journal.verify_chain()["intact"]
    undo_journal.prepare()                                    # sets "pending" -- bookkeeping, not hashed
    assert undo_journal.verify_chain()["intact"]
    path = Path(os.environ["ARK_UNDO_JOURNAL"])
    data = json.loads(path.read_text())
    data[0]["inverse"]["arguments"]["destination"] = "C:\\somewhere-else"
    path.write_text(json.dumps(data))
    status = ledger.status()
    assert status["journal_text"] == "modified at entry 0"


def test_audit_chain_status_text(stack):
    w = stack["work"]
    submit(stack, "move it", [step("move_file", source=str(w / "a.txt"), destination=str(w / "sub"))])
    assert ledger.status()["audit_text"] == "log intact"
    data = json.loads(Path(activity_log.LOG_PATH).read_text())
    data["entries"][1]["decision"] = "deny"
    Path(activity_log.LOG_PATH).write_text(json.dumps(data))
    assert ledger.status()["audit_text"] == "modified at entry 1"


# ═══ timeline, filters, diffs, privacy ══════════════════════════════════
def five_actions(s):
    """The R1 exit-criteria set: window move, focus assist (fake), file move, rename, recycle."""
    from app import system_settings as ss
    state = {"focus_assist": "off"}
    ss._READERS["focus_assist"] = lambda: state["focus_assist"]
    ss._WRITERS["focus_assist"] = lambda v: state.__setitem__("focus_assist", v)
    reg = s["runtime"].tool_registry
    from app.tool_registry import build_device_control_tools
    for t in build_device_control_tools():
        reg.register(t, overwrite=True)
    w = s["work"]
    submit(s, "move notepad", [step("move_window", process_image="notepad.exe", x=10, y=20)], origin="voice")
    submit(s, "do not disturb", [step("set_focus_assist", mode="priority")], origin="hotkey")
    submit(s, "file it", [step("move_file", source=str(w / "a.txt"), destination=str(w / "sub"))], origin="voice")
    submit(s, "rename it", [step("rename_file", path=str(w / "sub" / "a.txt"), new_name="b.txt")], origin="voice")
    submit(s, "bin it", [step("recycle_file", path=str(w / "sub" / "b.txt"))], origin="voice")
    return state


def test_five_actions_appear_with_correct_diffs(stack, monkeypatch):
    from app import system_settings as ss
    monkeypatch.setattr(ss, "_READERS", dict(ss._READERS))
    monkeypatch.setattr(ss, "_WRITERS", dict(ss._WRITERS))
    five_actions(stack)
    w, d = stack["work"], stack["desk"]
    rows = [r for r in ledger.timeline() if r.get("undo_id")]
    by_tool = {r["tool_name"]: r for r in rows}
    assert set(by_tool) == {"move_window", "set_focus_assist", "move_file", "rename_file", "recycle_file"}
    assert [r["tool_name"] for r in rows] == ["recycle_file", "rename_file", "move_file", "set_focus_assist", "move_window"]
    mw = by_tool["move_window"]["diff"]
    assert mw["program"] == "notepad.exe" and mw["before"]["rect"] == [100, 100, 900, 700] and mw["after"]["rect"][:2] == [10, 20]
    assert by_tool["set_focus_assist"]["diff"] == {"kind": "setting", "setting": "focus_assist",
                                                   "before": {"value": "off"}, "after": {"value": "priority"}}
    mf = by_tool["move_file"]["diff"]
    assert mf["before"]["path"] == str(w / "a.txt") and mf["after"]["path"] == str(w / "sub" / "a.txt")
    assert mf["after"]["size"] == len(SECRET)
    assert by_tool["rename_file"]["diff"]["after"]["path"] == str(w / "sub" / "b.txt")
    assert by_tool["recycle_file"]["diff"] == {"kind": "file", "before": {"path": str(w / "sub" / "b.txt")},
                                               "after": {"in_recycle_bin": True}}
    assert all(r["reversible"] and r["undo_state"] == "can undo" for r in rows)
    text = json.dumps(ledger.timeline())
    assert SECRET not in text and "notes - Notepad" not in text           # no contents, no window titles


def test_filters_by_time_task_and_origin(stack, monkeypatch):
    from app import system_settings as ss
    monkeypatch.setattr(ss, "_READERS", dict(ss._READERS))
    monkeypatch.setattr(ss, "_WRITERS", dict(ss._WRITERS))
    five_actions(stack)
    assert {r["tool_name"] for r in ledger.timeline(origin="hotkey")} == {"set_focus_assist"}
    some = next(r for r in ledger.timeline() if r["tool_name"] == "move_file")
    assert {r["tool_name"] for r in ledger.timeline(task_id=some["task_id"])} == {"move_file"}
    assert ledger.timeline(since=time.time() + 60) == []


def test_journal_only_and_expired_rows(stack):
    undo_journal.record("move_file", "filesystem.move", {}, {"summary": "outside the runtime",
                                                             "inverse": {"tool_name": "move_file", "arguments": {}}})
    assert any(r["source"] == "journal" and r["summary"] == "outside the runtime" for r in ledger.timeline())
    activity_log.log_action(tool_name="move_file", decision="allow", result_status="executed",
                            undo_id="undo_0000000000000000")
    gone = next(r for r in ledger.timeline() if r["undo_id"] == "undo_0000000000000000")
    assert gone["undo_state"] == "too old to undo" and gone["reversible"] is False


# ═══ the API and the Undo button ═══════════════════════════════════════
def test_ledger_api_reads_and_requires_the_window_for_changes(stack):
    c, w = stack["client"], stack["work"]
    submit(stack, "move it", [step("move_file", source=str(w / "a.txt"), destination=str(w / "sub"))])
    body = c.get("/api/v1/settings/ledger").json()
    assert body["audit_text"] == "log intact" and body["journal"]["retention_days"] == 14 and body["rows"]
    assert c.get("/api/v1/settings/ledger?origin=hacker").status_code == 400
    assert c.put("/api/v1/settings/ledger/retention", json={"days": 5}).status_code == 400          # no header
    assert c.put("/api/v1/settings/ledger/retention", headers={"X-ARK-Settings": "1"}, json={"days": 5}).status_code == 403
    assert c.put("/api/v1/settings/ledger/retention", headers=WINDOW, json={"days": 0}).status_code == 400
    assert c.put("/api/v1/settings/ledger/retention", headers=WINDOW, json={"days": 5}).json()["journal"]["retention_days"] == 5
    uid = body["rows"][0]["undo_id"]
    assert c.post(f"/api/v1/settings/ledger/{uid}/undo", headers={"X-ARK-Settings": "1"}).status_code == 403
    assert c.post("/api/v1/settings/ledger/undo_ffffffffffffffff/undo", headers=WINDOW).status_code == 404
    assert c.post("/api/v1/settings/ledger/..%2Fx/undo", headers=WINDOW).status_code == 404


def test_undo_two_actions_from_the_ledger(stack, monkeypatch):
    from app import system_settings as ss
    monkeypatch.setattr(ss, "_READERS", dict(ss._READERS))
    monkeypatch.setattr(ss, "_WRITERS", dict(ss._WRITERS))
    state = five_actions(stack)
    c, w, d = stack["client"], stack["work"], stack["desk"]
    rows = {r["tool_name"]: r for r in c.get("/api/v1/settings/ledger").json()["rows"] if r.get("undo_id")}
    # 1) the window move: its inverse is LOW, so Balanced lets it happen after the click on Undo
    t = c.post(f"/api/v1/settings/ledger/{rows['move_window']['undo_id']}/undo", headers=WINDOW).json()
    assert t["status"] == "completed", t
    assert d.win[101]["rect"] == [100, 100, 900, 700]
    # 2) the recycle: its inverse (restore) is MEDIUM, so it asks; Approve in the window is a click
    t = c.post(f"/api/v1/settings/ledger/{rows['recycle_file']['undo_id']}/undo", headers=WINDOW).json()
    assert t["status"] == "waiting_for_approval"
    a = c.post(f"/api/v1/settings/approvals/{t['pending_approval_id']}/approve", headers=WINDOW, json={})
    assert a.status_code == 200 and a.json()["channel"] == "click"
    done = c.post(f"/api/v1/agent/tasks/{t['task_id']}/resume", json={"approval_id": t["pending_approval_id"]}).json()
    assert done["status"] == "completed", done
    assert (w / "sub" / "b.txt").read_text() == SECRET
    after = {r["tool_name"]: r for r in c.get("/api/v1/settings/ledger").json()["rows"] if r.get("undo_id")}
    assert after["move_window"]["undo_state"] == "undone" and after["recycle_file"]["undo_state"] == "undone"
    assert after["rename_file"]["undo_state"] == "can undo" and state["focus_assist"] == "priority"
    undo_rows = [r for r in c.get("/api/v1/settings/ledger?origin=window").json()["rows"] if r["tool_name"] != "undo_action"]
    assert {r["tool_name"] for r in undo_rows} >= {"restore_window_placement", "restore_from_recycle_bin"}


# ═══ structural ════════════════════════════════════════════════════════
def test_no_agent_tool_can_read_the_ledger():
    from app.tool_registry import ToolRegistry as R, register_default_tools
    reg = R()
    register_default_tools(reg)
    modules = {getattr(reg.get(n), "handler", None).__module__ for n in reg.list_tool_names()
               if getattr(reg.get(n), "handler", None) is not None}
    for mod in modules | {"app.tool_registry", "app.agent_runtime", "app.execution_boundary"}:
        path = REPO / (mod.replace(".", os.sep) + ".py")
        if path.exists():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            names = {a.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
            mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
            assert "ledger" not in names and "app.ledger" not in mods, mod


def test_ledger_routes_are_not_on_the_agent_router(stack):
    from app.agent_communication import create_agent_api_router
    assert not any("ledger" in r.path for r in create_agent_api_router(stack["host"]).routes)
