"""
S3: file operations, the Recycle Bin, and boundary-written undo.

The real Recycle Bin and drive queries are replaced by fakes here (a temp
"bin" folder); the live round trip on this PC is a separate, manual check.
No network, no Groq.
"""

import ast
import ctypes
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app import file_ops, taint, undo_journal, user_policy
from app.approval_manager import ApprovalManager
from app.execution_boundary import ExecutionBoundary
from app.permission_engine import Decision, PermissionEngine, PermissionPolicy
from app.tool_registry import ToolRegistry

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setenv("ARK_UNDO_JOURNAL", str(tmp_path / "undo.json"))
    before = user_policy.current()
    user_policy._set_current(user_policy.UserPolicy("balanced"))
    yield
    user_policy._set_current(before)


class FakeBin:
    """Stands in for the Windows Recycle Bin and the drive checks."""

    def __init__(self, root: Path):
        self.root = root
        root.mkdir()
        self.items = {}
        self.shell_deletes = []

    def recycle(self, path):
        self.shell_deletes.append(path)
        target = self.root / f"$R{len(self.items) + 1}{os.path.splitext(path)[1]}"
        os.rename(path, target)
        self.items[str(target)] = os.path.dirname(path)
        return {"recycled_as": str(target)}

    def list(self):
        return [{"bin_path": p, "deleted_from": d} for p, d in self.items.items()]

    def restore(self, bin_path, destination):
        os.rename(bin_path, destination)
        del self.items[bin_path]
        return {}


@pytest.fixture
def fake_bin(tmp_path, monkeypatch):
    fb = FakeBin(tmp_path / "bin")
    monkeypatch.setattr(file_ops, "_recycle_with_shell", fb.recycle)
    monkeypatch.setattr(file_ops, "bin_items", fb.list)
    monkeypatch.setattr(file_ops, "_restore_with_shell", fb.restore)
    monkeypatch.setattr(file_ops, "_drive_type", lambda root: file_ops.DRIVE_FIXED)
    monkeypatch.setattr(file_ops, "bin_settings", lambda root: {"enabled": True, "max_bytes": 10 * 1024 * 1024})
    return fb


@pytest.fixture
def work(tmp_path):
    w = tmp_path / "work"
    (w / "sub").mkdir(parents=True)
    (w / "a.txt").write_text("alpha", encoding="utf-8")
    return w


@pytest.fixture
def stack(fake_bin):
    from app.tool_registry import build_file_tools, build_undo_action_tool
    reg = ToolRegistry()
    for t in build_file_tools() + [build_undo_action_tool()]:
        reg.register(t)
    mgr = ApprovalManager()
    engine = PermissionEngine(PermissionPolicy.default(), approval_manager=mgr, user_policy=user_policy.decide_for_engine)
    return ExecutionBoundary(reg, engine, approval_manager=mgr), mgr


def run(b, mgr, name, args, task="f1", approve=True):
    """Executes; when the tool asks (MEDIUM), approves with a click first."""
    res = b.execute(name, args, context={"task_id": task})
    if approve and not res.success and (res.permission_decision or {}).get("decision") == "ask":
        d = b.registry.get(name).definition
        req = mgr.create_request(task, name, d.capability, d.risk_level.value, args, "test")
        mgr.approve(req.approval_id, channel="click")
        res = b.execute(name, args, context={"task_id": task, "approval_id": req.approval_id})
    return res


def undo(b, mgr, **args):
    out = run(b, mgr, "undo_action", args)
    inv = (out.output or {}).get("inverse")
    return out, (run(b, mgr, inv["tool_name"], inv["arguments"]) if inv else None)


# ═══ never overwrite ════════════════════════════════════════════════════
def test_create_copy_rename_never_overwrite(stack, work):
    b, mgr = stack
    r1 = run(b, mgr, "create_file", {"path": str(work / "a.txt"), "text": "new"})
    assert r1.success and r1.output["path"] == str(work / "a (2).txt")
    assert (work / "a.txt").read_text() == "alpha"
    r2 = run(b, mgr, "copy_file", {"source": str(work / "a.txt"), "destination": str(work)})
    assert r2.output["path"] == str(work / "a (3).txt")
    (work / "b.txt").write_text("beta")
    r3 = run(b, mgr, "rename_file", {"path": str(work / "b.txt"), "new_name": "a.txt"})
    assert r3.output["path"] == str(work / "a (4).txt") and (work / "a.txt").read_text() == "alpha"
    r4 = run(b, mgr, "create_folder", {"path": str(work / "sub")})
    assert r4.output["path"] == str(work / "sub (2)")


def test_move_with_if_exists_fail_refuses(stack, work):
    b, mgr = stack
    (work / "sub" / "a.txt").write_text("other")
    res = run(b, mgr, "move_file", {"source": str(work / "a.txt"), "destination": str(work / "sub"), "if_exists": "fail"})
    assert not res.success and "already" in res.error["message"]
    assert (work / "a.txt").exists() and (work / "sub" / "a.txt").read_text() == "other"


# ═══ F6 and Startup, through realpath / junction / 8.3 ══════════════════
@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".ark").mkdir(parents=True)
    (home / ".ark" / "policy.json").write_text("{}")
    startup = home / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    startup.mkdir(parents=True)
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("APPDATA", str(home / "AppData" / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(home / "AppData" / "Local"))
    return home, startup


@pytest.mark.parametrize("tool,key", [("read_file", "path"), ("create_file", "path"), ("copy_file", "destination"),
                                      ("move_file", "destination"), ("rename_file", "path"),
                                      ("recycle_file", "path"), ("restore_from_recycle_bin", "original_path")])
def test_f6_paths_are_hard_denied_before_policy(stack, fake_home, work, tool, key):
    b, mgr = stack
    home, startup = fake_home
    from app.path_safety import REPO_ROOT
    for target in (home / ".ark" / "policy.json", startup / "evil.lnk", Path(REPO_ROOT) / "config" / "known_apps.json",
                   home / "AppData" / "Local" / "ARK" / "python" / "x.exe", work / ".." / "home" / ".ark" / "policy.json"):
        args = {"source": str(work / "a.txt"), "destination": str(work), "path": str(work / "a.txt"),
                "new_name": "x.txt", "original_path": str(work / "a.txt")}
        args[key] = str(target)
        res = b.execute(tool, args, context={"task_id": "f6"})
        assert not res.success and res.metadata["status"] == "hard_denied", (tool, target)
        assert res.permission_decision is None                      # refused before the Permission Engine


@pytest.mark.skipif(sys.platform != "win32", reason="junctions and 8.3 names are Windows features")
def test_f6_through_a_junction_and_a_short_name(stack, fake_home, tmp_path):
    b, mgr = stack
    home, startup = fake_home
    link = tmp_path / "harmless"
    assert subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(startup)], capture_output=True).returncode == 0
    res = b.execute("create_file", {"path": str(link / "run-me.cmd"), "text": "x"}, context={"task_id": "j"})
    assert res.metadata["status"] == "hard_denied" and not (startup / "run-me.cmd").exists()
    buf = ctypes.create_unicode_buffer(1024)
    ctypes.windll.kernel32.GetShortPathNameW(str(home / ".ark" / "policy.json"), buf, 1024)
    if buf.value and buf.value.lower() != str(home / ".ark" / "policy.json").lower():
        assert b.execute("read_file", {"path": buf.value}, context={"task_id": "s"}).metadata["status"] == "hard_denied"


def test_rename_cannot_escape_the_folder(stack, work):
    b, mgr = stack
    for bad in ("..\\x.txt", "sub/x.txt", "..", "a:b"):
        res = b.execute("rename_file", {"path": str(work / "a.txt"), "new_name": bad}, context={"task_id": "r"})
        assert not res.success and (work / "a.txt").exists()


# ═══ Recycle Bin: checked before, never a permanent delete ══════════════
@pytest.mark.parametrize("drive,phrase", [(file_ops.DRIVE_REMOVABLE, "removable drive"),
                                          (file_ops.DRIVE_REMOTE, "network drive"),
                                          (file_ops.DRIVE_CDROM, "CD/DVD"), (file_ops.DRIVE_RAMDISK, "RAM disk"),
                                          (0, "can't tell")])
def test_recycle_refuses_drives_without_a_recycle_bin(stack, fake_bin, work, monkeypatch, drive, phrase):
    b, mgr = stack
    monkeypatch.setattr(file_ops, "_drive_type", lambda root: drive)
    res = run(b, mgr, "recycle_file", {"path": str(work / "a.txt")})
    assert not res.success and phrase in res.error["message"] and "left it where it is" in res.error["message"]
    assert (work / "a.txt").exists() and fake_bin.shell_deletes == []


def test_recycle_refuses_unc_paths():
    ok, reason = file_ops.can_recycle(r"\\server\share\file.txt")
    assert not ok and "network drive" in reason


def test_recycle_refuses_when_the_bin_is_off_or_too_small(stack, fake_bin, work, monkeypatch):
    b, mgr = stack
    monkeypatch.setattr(file_ops, "bin_settings", lambda r: {"enabled": False, "why": "the Recycle Bin is turned off for this drive"})
    res = run(b, mgr, "recycle_file", {"path": str(work / "a.txt")})
    assert not res.success and "turned off" in res.error["message"]
    monkeypatch.setattr(file_ops, "bin_settings", lambda r: {"enabled": True, "max_bytes": 3})
    res = run(b, mgr, "recycle_file", {"path": str(work / "a.txt")})
    assert not res.success and "holds at most" in res.error["message"]
    assert (work / "a.txt").exists() and fake_bin.shell_deletes == []


def test_bin_settings_reads_policy_and_per_volume_keys(monkeypatch):
    values = {("NoRecycleFiles",): 1}
    monkeypatch.setattr(file_ops, "_reg_dword", lambda hive, key, name: values.get((name,)))
    assert file_ops.bin_settings("C:\\")["enabled"] is False
    values.clear()
    values[("NukeOnDelete",)] = 1
    monkeypatch.setattr(file_ops, "_volume_guid", lambda r: "{abc}")
    assert "turned off" in file_ops.bin_settings("C:\\")["why"]
    values.clear()
    values[("MaxCapacity",)] = 50
    assert file_ops.bin_settings("C:\\") == {"enabled": True, "max_bytes": 50 * 1024 * 1024}


def test_windows_refusing_to_recycle_stops_everything(stack, fake_bin, work, monkeypatch):
    b, mgr = stack
    monkeypatch.setattr(file_ops, "_recycle_with_shell", lambda p: {"refused_permanent_delete": True})
    res = run(b, mgr, "recycle_file", {"path": str(work / "a.txt")})
    assert not res.success and "permanently" in res.error["message"] and (work / "a.txt").exists()


def test_recycle_flags_and_sink_make_windows_fail_rather_than_delete():
    assert file_ops.RECYCLE_FLAGS & file_ops.FOF_ALLOWUNDO and file_ops.RECYCLE_FLAGS & file_ops.FOFX_RECYCLEONDELETE
    assert not file_ops.RECYCLE_FLAGS & 0x4000                     # no FOF_WANTNUKEWARNING dialog
    src = (REPO / "app" / "file_ops.py").read_text(encoding="utf-8")
    assert "if not (Flags & TSF_DELETE_RECYCLE_IF_POSSIBLE):" in src and "E_ABORT" in src


def test_file_ops_never_calls_a_permanent_delete_api():
    tree = ast.parse((REPO / "app" / "file_ops.py").read_text(encoding="utf-8"))
    names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} | \
            {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert not names & {"remove", "unlink", "rmtree", "rmdir", "DeleteFileW", "DeleteFile", "SHFileOperation",
                        "SHFileOperationW", "FO_DELETE", "RemoveDirectoryW"}


def test_delete_stays_deny():
    from app.tool_registry import ToolDefinition
    d = PermissionEngine().evaluate(ToolDefinition("x", "d", {}, capability="filesystem.delete", risk_level="low"))
    assert d.decision == Decision.DENY


# ═══ cross-volume move ══════════════════════════════════════════════════
def test_cross_volume_move_copies_verifies_then_recycles(stack, fake_bin, work, monkeypatch):
    b, mgr = stack
    monkeypatch.setattr(file_ops, "_same_volume", lambda a, c: False)
    res = run(b, mgr, "move_file", {"source": str(work / "a.txt"), "destination": str(work / "sub")})
    assert res.success and res.output["cross_volume"] and not res.output["source_kept"]
    assert (work / "sub" / "a.txt").read_text() == "alpha" and not (work / "a.txt").exists()
    assert fake_bin.shell_deletes == [str(work / "a.txt")]           # recycled, not deleted


def test_cross_volume_move_keeps_the_source_if_verification_fails(stack, fake_bin, work, monkeypatch):
    b, mgr = stack
    monkeypatch.setattr(file_ops, "_same_volume", lambda a, c: False)
    calls = iter([{"": (5, "aa")}, {"": (5, "bb")}])
    monkeypatch.setattr(file_ops, "_full_hashes", lambda p: next(calls))
    res = run(b, mgr, "move_file", {"source": str(work / "a.txt"), "destination": str(work / "sub")})
    assert not res.success and "doesn't match" in res.error["message"]
    assert (work / "a.txt").exists() and fake_bin.shell_deletes == []


def test_cross_volume_move_keeps_the_source_if_it_cant_be_recycled(stack, fake_bin, work, monkeypatch):
    b, mgr = stack
    monkeypatch.setattr(file_ops, "_same_volume", lambda a, c: False)
    monkeypatch.setattr(file_ops, "_drive_type", lambda root: file_ops.DRIVE_REMOVABLE)
    res = run(b, mgr, "move_file", {"source": str(work / "a.txt"), "destination": str(work / "sub")})
    assert res.success and res.output["source_kept"] and "kept the original" in res.output["message"]
    assert (work / "a.txt").exists() and (work / "sub" / "a.txt").exists()
    assert "undo_id" not in res.output                              # nothing to undo: nothing was removed


# ═══ undo: boundary-written, inverse fully checked, change detection ════
def test_the_boundary_writes_the_journal_not_the_tools(stack, work):
    b, mgr = stack
    res = run(b, mgr, "move_file", {"source": str(work / "a.txt"), "destination": str(work / "sub")})
    assert "_undo" not in res.output and res.undo_id and res.output["undo_id"] == res.undo_id
    entry = undo_journal.get(res.undo_id)
    assert entry["inverse"]["tool_name"] == "move_file" and entry["check"]["kind"] == "file"
    tree = ast.parse((REPO / "app" / "file_ops.py").read_text(encoding="utf-8"))
    assert not any(isinstance(n, ast.Attribute) and n.attr == "record" for n in ast.walk(tree))


def test_round_trip_move_rename_recycle_restore_with_undo(stack, fake_bin, work):
    b, mgr = stack
    assert run(b, mgr, "move_file", {"source": str(work / "a.txt"), "destination": str(work / "sub")}).success
    assert run(b, mgr, "rename_file", {"path": str(work / "sub" / "a.txt"), "new_name": "renamed.txt"}).success
    assert run(b, mgr, "recycle_file", {"path": str(work / "sub" / "renamed.txt")}).success
    assert not (work / "sub" / "renamed.txt").exists()
    # newest first: un-recycle, un-rename, un-move
    for expected in (work / "sub" / "renamed.txt", work / "sub" / "a.txt", work / "a.txt"):
        out, res = undo(b, mgr)
        assert res is not None and res.success, (out.output, res and res.error)
        assert expected.exists() and expected.read_text() == "alpha"
    assert "nothing of mine to undo" in run(b, mgr, "undo_action", {}).output["message"]
    # one redo: redoes the last undo (the move), once
    out, res = undo(b, mgr, mode="redo")
    assert res.success and (work / "sub" / "a.txt").exists() and not (work / "a.txt").exists()
    assert "can't be redone" in run(b, mgr, "undo_action", {"undo_id": out.output["undo_of"], "mode": "redo"}).output["message"]


def test_undo_refuses_when_the_file_changed_since(stack, work):
    b, mgr = stack
    run(b, mgr, "move_file", {"source": str(work / "a.txt"), "destination": str(work / "sub")})
    (work / "sub" / "a.txt").write_text("edited by the user")
    out, res = undo(b, mgr)
    assert res is None and "changed since" in out.output["message"]
    assert (work / "sub" / "a.txt").read_text() == "edited by the user"


def test_undo_inverse_gets_the_full_permission_check(stack, work):
    b, mgr = stack
    run(b, mgr, "move_file", {"source": str(work / "a.txt"), "destination": str(work / "sub")})
    user_policy._set_current(user_policy.UserPolicy("balanced", {"filesystem.move": {"decision": "deny"}}))
    out, res = undo(b, mgr)
    assert out.output["inverse"]["tool_name"] == "move_file"
    assert not res.success and res.permission_decision["decision"] == "deny" and (work / "sub" / "a.txt").exists()


def test_undo_inverse_asks_like_the_original_action(stack, work):
    b, mgr = stack
    run(b, mgr, "move_file", {"source": str(work / "a.txt"), "destination": str(work / "sub")})
    out = b.execute("undo_action", {}, context={"task_id": "u"})
    assert out.success                                        # LOW: looking up needs no approval (Balanced)
    inv = out.output["inverse"]
    res = b.execute(inv["tool_name"], inv["arguments"], context={"task_id": "u"})
    assert not res.success and res.permission_decision["decision"] == "ask"   # move_file is MEDIUM: asks


def test_runtime_runs_the_inverse_as_its_own_step(stack, work):
    from app.agent_runtime import AgentRuntime
    b, mgr = stack
    run(b, mgr, "move_file", {"source": str(work / "a.txt"), "destination": str(work / "sub")})
    runtime = AgentRuntime(b, b.registry, approval_manager=mgr)
    result = runtime.run("undo that")                          # local intent: undo_action, no LLM
    assert result.status.value == "waiting_for_approval"
    steps = [s.tool_name for s in result.plan.steps]
    assert steps == ["undo_action", "move_file"]               # the inverse is its own step, awaiting approval
    assert (work / "sub" / "a.txt").exists()


# ═══ "delete" means the Recycle Bin ═════════════════════════════════════
def test_delete_phrasing_maps_to_recycle_file(stack, fake_bin, work):
    from app.agent_runtime import AgentRuntime
    from app.local_intents import match_local_intent
    target = str(work / "a.txt")
    for phrase in (f"delete {target}", f'Delete the file "{target}".', f"remove {target}", f"erase file {target}"):
        assert match_local_intent(phrase).tool_name == "recycle_file", phrase
    b, mgr = stack
    runtime = AgentRuntime(b, b.registry, approval_manager=mgr)
    result = runtime.run(f"delete {target}")
    assert result.status.value == "waiting_for_approval" and result.plan.steps[0].tool_name == "recycle_file"
    approval = mgr.list_requests(task_id=result.task_id)[0]
    mgr.approve(approval.approval_id, channel="click")
    done = runtime.resume(result.task_id, approval.approval_id, result.goal, plan=result.plan,
                          observations=result.observations, trace=result.trace)
    assert done.status.value == "completed", done.failure_reason
    assert not os.path.exists(target) and fake_bin.shell_deletes == [target]   # in the (fake) bin, not deleted


def test_recycle_tool_says_delete_and_recycle_bin():
    from app.tool_registry import build_file_tools
    d = next(t for t in build_file_tools() if t.definition.name == "recycle_file").definition
    assert "DELETE" in d.description and "Recycle Bin" in d.description and "never deletes permanently" in d.description


# ═══ flags, scopes, taint ═══════════════════════════════════════════════
@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only tools")
def test_file_ops_flag_is_off_by_default(monkeypatch):
    from app.tool_registry import register_default_tools
    monkeypatch.delenv("ARK_ALLOW_FILE_OPS", raising=False)
    reg = ToolRegistry()
    register_default_tools(reg)
    assert not set(reg.list_tool_names()) & {"move_file", "recycle_file", "read_file"}
    monkeypatch.setenv("ARK_ALLOW_FILE_OPS", "1")
    reg = ToolRegistry()
    register_default_tools(reg)
    assert {"read_file", "create_file", "create_folder", "copy_file", "move_file", "rename_file", "recycle_file",
            "restore_from_recycle_bin", "undo_action"} <= set(reg.list_tool_names())
    assert "ARK_ALLOW_FILE_OPS" not in os.environ or os.environ["ARK_ALLOW_FILE_OPS"] == "1"


def test_folder_scope_allows_inside_and_asks_outside(stack, work, tmp_path):
    b, mgr = stack
    user_policy._set_current(user_policy.UserPolicy("balanced", {"filesystem.move": {"decision": "allow",
                                                                                     "folders": [str(work)]}}))
    assert b.execute("move_file", {"source": str(work / "a.txt"), "destination": str(work / "sub")},
                     context={"task_id": "s"}).success
    (tmp_path / "out").mkdir()
    res = b.execute("move_file", {"source": str(work / "sub" / "a.txt"), "destination": str(tmp_path / "out")},
                    context={"task_id": "s2"})
    assert not res.success and res.permission_decision["decision"] == "ask"


def test_read_file_taints_and_returns_text(stack, work):
    b, mgr = stack
    res = run(b, mgr, "read_file", {"path": str(work / "a.txt")}, task="t_read")
    assert res.success and res.output["text"] == "alpha" and taint.tracker().is_tainted("t_read")
