"""Part A fixes before B4 (docs/proposal_branch.md, "Part A fixes"):

A1  the git detector fails closed (no false "0 tracked")
A2  the preview never reads a cloud placeholder
A3  a case-only rename keeps one file
A4  rewind cards show the real step risk plus "Needs a click: ..."
"""
import builtins
import ctypes
import io
import os
import sys

import pytest

from app import card_view, preview

WINDOWS = sys.platform == "win32"


# ═══ A2: the preview never reads a cloud placeholder ═══════════════════
def _set_attr(path, attr):
    k = ctypes.windll.kernel32
    cur = k.GetFileAttributesW(str(path))
    assert k.SetFileAttributesW(str(path), cur | attr)


@pytest.fixture
def no_reads(monkeypatch):
    """Spies on every way the preview could open a file: open, io.open,
    os.open and CreateFileW. Opening a watched path fails the test."""
    watched, opened = set(), []

    def check(path):
        if os.path.normcase(os.path.abspath(str(path))) in watched:
            opened.append(str(path))
            raise AssertionError(f"{path} was opened")

    real_open, real_os_open = builtins.open, os.open

    def spy_open(path, *a, **k):
        if isinstance(path, (str, bytes, os.PathLike)):
            check(os.fsdecode(path))
        return real_open(path, *a, **k)

    def spy_os_open(path, *a, **k):
        check(os.fsdecode(path))
        return real_os_open(path, *a, **k)
    monkeypatch.setattr(builtins, "open", spy_open)
    monkeypatch.setattr(io, "open", spy_open)
    monkeypatch.setattr(os, "open", spy_os_open)
    if WINDOWS:
        k32 = ctypes.windll.kernel32
        real_create = k32.CreateFileW

        def spy_create(path, *a):
            check(path)
            return real_create(path, *a)
        monkeypatch.setattr(k32, "CreateFileW", spy_create)

    def watch(path):
        watched.add(os.path.normcase(os.path.abspath(str(path))))
    return watch, opened


def _fake_attrs(monkeypatch, path, attr):
    """Reports `attr` for `path` from os.stat. Windows lets only the cloud
    filter driver set the RECALL_* bits, so they are simulated here."""
    real_stat = os.stat
    target = os.path.normcase(os.path.abspath(str(path)))

    class St:
        def __init__(self, st):
            self._st = st

        def __getattr__(self, name):
            v = getattr(self._st, name)
            return v | attr if name == "st_file_attributes" else v

    def spy_stat(p, *a, **k):
        st = real_stat(p, *a, **k)
        if isinstance(p, (str, os.PathLike)) and os.path.normcase(os.path.abspath(os.fspath(p))) == target:
            return St(st)
        return st
    monkeypatch.setattr(os, "stat", spy_stat)


@pytest.mark.skipif(not WINDOWS, reason="file attributes are Windows only")
@pytest.mark.parametrize("attr", ["offline", "recall_on_open", "recall_on_data_access"])
@pytest.mark.parametrize("tool", ["move_file", "rename_file", "copy_file", "recycle_file"])
def test_the_preview_never_opens_a_cloud_placeholder(tmp_path, monkeypatch, no_reads, attr, tool):
    watch, opened = no_reads
    (tmp_path / "Docs").mkdir()
    ph = tmp_path / "cloud.docx"
    ph.write_bytes(b"only in the cloud" * 500)
    size, mtime = os.stat(ph).st_size, os.stat(ph).st_mtime_ns
    if attr == "offline":
        _set_attr(ph, preview.FILE_ATTRIBUTE_OFFLINE)            # the real attribute, on disk
        assert os.stat(ph).st_file_attributes & preview.FILE_ATTRIBUTE_OFFLINE
    else:
        _fake_attrs(monkeypatch, ph, {"recall_on_open": preview.FILE_ATTRIBUTE_RECALL_ON_OPEN,
                                      "recall_on_data_access": preview.FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS}[attr])
    watch(ph)
    args = {"move_file": {"source": str(ph), "destination": str(tmp_path / "Docs")},
            "rename_file": {"path": str(ph), "new_name": "cloud-2.docx"},
            "copy_file": {"source": str(ph), "destination": str(tmp_path / "Docs")},
            "recycle_file": {"path": str(ph)}}[tool]
    change = getattr(preview, "dr_" + tool)(args, preview.World())
    assert opened == []
    assert change["online_only"] == [""]
    assert change["stamps"][""] == [size, mtime, None]              # metadata only
    row = card_view.describe_change(tool, change, str(tmp_path))
    assert row["note"].endswith("previewed only (online-only file)")


@pytest.mark.skipif(not WINDOWS, reason="file attributes are Windows only")
def test_a_placeholder_inside_a_folder_is_named_and_the_rest_are_stamped(tmp_path, no_reads):
    watch, opened = no_reads
    box = tmp_path / "Box"
    box.mkdir()
    (box / "local.txt").write_text("here", encoding="utf-8")
    ph = box / "cloud.pdf"
    ph.write_bytes(b"x" * 2000)
    _set_attr(ph, preview.FILE_ATTRIBUTE_OFFLINE)
    watch(ph)
    change = preview.dr_move_file({"source": str(box), "destination": str(tmp_path / "Archive")}, preview.World())
    assert opened == [] and change["online_only"] == ["cloud.pdf"]
    assert change["stamps"]["cloud.pdf"][2] is None and change["stamps"]["local.txt"][2]   # the local file is hashed


def test_an_ordinary_file_is_still_fingerprinted_and_the_change_is_unchanged(tmp_path):
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    change = preview.dr_move_file({"source": str(tmp_path / "a.txt"), "destination": str(tmp_path / "b.txt")},
                                  preview.World())
    assert "online_only" not in change and isinstance(change["stamps"][""][2], str)
    assert "previewed only" not in card_view.describe_change("move_file", change, str(tmp_path))["note"]


# ═══ A3: a case-only rename keeps one file ═════════════════════════════
from app import file_ops, rehearsal  # noqa: E402
from tests.test_file_ops_s3 import fake_bin  # noqa: E402,F401  (fixture)
from tests.test_ledger_r1 import step, submit  # noqa: E402,F401
from tests.test_rewind_r2 import stack, say  # noqa: E402,F401  (fixture)
from tests.test_system_control_s2 import desk  # noqa: E402,F401  (fixture)


def names(folder):
    return sorted(os.listdir(folder))


def test_a_case_only_rename_of_a_file_renames_in_place(tmp_path):
    (tmp_path / "report.txt").write_text("r", encoding="utf-8")
    out = file_ops.rename_file({"path": str(tmp_path / "report.txt"), "new_name": "Report.txt"})
    assert names(tmp_path) == ["Report.txt"] and out["path"].endswith("Report.txt")
    file_ops.move_file(out["_undo"]["inverse"]["arguments"])             # undo: back to the old case
    assert names(tmp_path) == ["report.txt"]


def test_a_case_only_rename_of_a_folder_renames_in_place(tmp_path):
    (tmp_path / "Notes").mkdir()
    (tmp_path / "Notes" / "n.txt").write_text("n", encoding="utf-8")
    out = file_ops.rename_file({"path": str(tmp_path / "Notes"), "new_name": "NOTES"})
    assert names(tmp_path) == ["NOTES"] and names(tmp_path / "NOTES") == ["n.txt"]
    file_ops.move_file(out["_undo"]["inverse"]["arguments"])             # not moved "into" itself
    assert names(tmp_path) == ["Notes"] and names(tmp_path / "Notes") == ["n.txt"]
    file_ops.move_file({"source": str(tmp_path / "Notes"), "destination": str(tmp_path / "notes")})
    assert names(tmp_path) == ["notes"]                                  # a case-only move_file, too


def test_a_real_collision_still_gets_a_number(tmp_path):
    (tmp_path / "Report.txt").write_text("the other one", encoding="utf-8")
    (tmp_path / "draft.txt").write_text("d", encoding="utf-8")
    out = file_ops.rename_file({"path": str(tmp_path / "draft.txt"), "new_name": "report.txt"})
    assert os.path.basename(out["path"]) == "report (2).txt"
    assert names(tmp_path) == ["Report.txt", "report (2).txt"]
    with pytest.raises(file_ops.FileOpError, match="already at"):        # if_exists=fail still refuses
        file_ops.move_file({"source": out["path"], "destination": str(tmp_path / "REPORT.txt"), "if_exists": "fail"})
    assert not file_ops.is_case_only_rename(str(tmp_path / "report (2).txt"), str(tmp_path / "REPORT.txt"))


@pytest.mark.parametrize("folder", [False, True])
def test_the_preview_and_the_rehearsal_agree_with_the_real_run(tmp_path, folder, fake_bin):
    tmp_path = tmp_path / "w"                      # fake_bin keeps its bin folder next to it
    tmp_path.mkdir()
    name, new = ("Notes", "NOTES") if folder else ("report.txt", "Report.txt")
    if folder:
        (tmp_path / name).mkdir()
        (tmp_path / name / "n.txt").write_text("n", encoding="utf-8")
    else:
        (tmp_path / name).write_text("r", encoding="utf-8")
    args = {"path": str(tmp_path / name), "new_name": new}
    change = preview.dr_rename_file(args, preview.World())
    assert change["path"].endswith(new) and "(2)" not in change["path"]
    rows = [{"n": 1, "tool": "rename_file", "decision": "asks", "change": change}]
    res = rehearsal.rehearse(rows, {1: args}, "t-case-only", mode="always")
    assert res["status"] == "done" and res["mismatch"] == [], res
    file_ops.rename_file(args)
    assert names(tmp_path) == [new]


def test_a_later_step_sees_the_new_case(tmp_path):
    (tmp_path / "report.txt").write_text("r", encoding="utf-8")
    w = preview.World()
    preview.dr_rename_file({"path": str(tmp_path / "report.txt"), "new_name": "Report.txt"}, w)
    back = preview.dr_rename_file({"path": str(tmp_path / "Report.txt"), "new_name": "report.txt"}, w)
    assert os.path.basename(back["path"]) == "report.txt"                # back in place, no "(2)"
    assert [os.path.basename(p) for p, *_ in [(e["path"],) for e in w.over.values()]] == ["report.txt"]


def test_undo_and_rewind_restore_the_original_case(stack):
    s, w = stack, stack["work"]
    (w / "report.txt").write_text("r", encoding="utf-8")
    (w / "Notes").mkdir()
    t = submit(s, "case a", [step("rename_file", path=str(w / "report.txt"), new_name="Report.txt")])
    assert t.status.value == "completed", t.error
    assert "Report.txt" in names(w) and "report.txt" not in names(w)
    t = submit(s, "undo it", [step("undo_action")])
    assert t.status.value == "completed", t.error
    assert "report.txt" in names(w) and "Report.txt" not in names(w) and "report (2).txt" not in names(w)
    import time as _time
    t0 = int(_time.time()) - 1
    t = submit(s, "case b", [step("rename_file", path=str(w / "Notes"), new_name="NOTES")])
    assert t.status.value == "completed" and "NOTES" in names(w)
    task = say(s, f"undo everything since @{t0}")
    s["mgr"].approve(task.pending_approval_id, channel="click")
    done = s["host"].resume_task(task.task_id, task.pending_approval_id)
    for _ in range(10):
        if done.status.value != "waiting_for_approval":
            break
        s["mgr"].approve(done.pending_approval_id, channel="click")
        done = s["host"].resume_task(done.task_id, done.pending_approval_id)
    assert done.status.value == "completed", done.error
    assert "Notes" in names(w) and "NOTES" not in names(w)


# ═══ A4: rewind cards show the real step risk ═══════════════════════════
REWIND_ARGS = {"plan_id": "rw_golden0000000000", "restore": ["Renamed report.txt", "Moved a.txt"],
               "skip": ["Recycled b.txt (it changed since)"], "cannot_undo": ["close window"]}
REWIND_GOLDEN = ("critical", "ask", "09687f80895e9a2d407b02ab005027b82ea7e6c8f1f8b800711dac67bb258481")  # on 7d8faf0


def test_rewind_wording_leaves_the_hash_and_the_engine_decision_unchanged():
    import copy
    from app.approval_manager import ApprovalManager, calculate_action_hash
    from app.permission_engine import PermissionEngine, PermissionPolicy
    from app.tool_registry import build_rewind_tools
    d = {t.definition.name: t.definition for t in build_rewind_tools()}["run_rewind"]
    args = copy.deepcopy(REWIND_ARGS)
    dec = PermissionEngine(PermissionPolicy.default()).evaluate(d, args, {"task_id": "t-golden"})
    assert (d.risk_level.value, dec.decision.value) == REWIND_GOLDEN[:2]
    assert calculate_action_hash("t-golden", "run_rewind", d.capability, d.risk_level.value, args) == REWIND_GOLDEN[2]
    req = ApprovalManager().create_request("t-golden", "run_rewind", d.capability, d.risk_level.value, args, "r",
                                           click_only=True)
    before = copy.deepcopy(req.arguments)
    v = card_view.build(req.to_dict())
    assert req.arguments == before and req.risk_level == "critical"      # the approval itself is untouched
    assert v["needs_click"] == "Needs a click: a rewind is always confirmed with a click."
    assert "risk" not in v                       # an unknown plan: the card keeps the run_rewind rating


def test_a_rewind_card_shows_the_highest_risk_of_what_it_puts_back(stack):
    s, w = stack, stack["work"]
    import time as _time
    t0 = int(_time.time()) - 1
    submit(s, "move a", [step("move_file", source=str(w / "a.txt"), destination=str(w / "sub"))])
    submit(s, "rename c", [step("rename_file", path=str(w / "c.txt"), new_name="c2.txt")])
    task = say(s, f"undo everything since @{t0}")
    req = s["mgr"].get_request(task.pending_approval_id)
    assert req.tool_name == "run_rewind" and req.risk_level == "critical" and req.required_channel == "click"
    from app.tool_registry import build_file_tools
    want = max((t.definition.risk_level.value for t in build_file_tools() if t.definition.name == "move_file"),
               key=["low", "medium", "high", "critical"].index)
    v = card_view.build(req.to_dict())
    assert v["kind"] == "rewind" and v["risk"] == want and v["risk"] != "critical"
    assert v["needs_click"].startswith("Needs a click: a rewind is always confirmed with a click")
    from ark.assistant.overlay import format_card_view
    assert format_card_view(v)["sections"].startswith(v["needs_click"])


# ═══ A1: the git detector fails closed ═════════════════════════════════
import subprocess  # noqa: E402
import time  # noqa: E402

from app import blast_radius  # noqa: E402


def _git_rows(repo):
    return [{"n": 1, "decision": "asks", "tool": "move_file",
             "change": {"kind": "move", "source": str(repo / "a.txt"), "path": str(repo.parent / "b.txt"),
                        "items": [["", "file", 1]], "cross_volume": False, "source_kept": False}}]


class _P:
    def __init__(self, rc=0, out=b"", err=b""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def _fake_git(monkeypatch, repo, ls):
    """git that answers rev-parse with `repo` and ls-files with ls(cmd)."""
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        if "--show-toplevel" in cmd:
            return _P(out=str(repo).replace("\\", "/").encode() + b"\n.git/index\n")
        if "--verify" in cmd:
            return _P(out=b"0123abcd\n")                          # HEAD has a commit
        return ls(cmd)
    monkeypatch.setattr(blast_radius.subprocess, "run", run)
    return calls


def _timeout(cmd):
    raise subprocess.TimeoutExpired(cmd, 0.1)


FAILURES = {
    "non_zero_exit": lambda cmd: _P(rc=128, err=b"fatal: something went wrong"),
    "lock_twice": lambda cmd: _P(rc=128, err=b"fatal: .git/index: Permission denied"),
    "timeout": _timeout,
    "empty_stdout": lambda cmd: _P(out=b""),                       # git said nothing about a.txt
    "cut_short": lambda cmd: _P(out=b"a.txt"),                     # no closing NUL
    "unreadable": lambda cmd: _P(out=b"\xff\xfe\0"),               # not UTF-8
}


@pytest.mark.parametrize("mode", sorted(FAILURES))
def test_every_git_failure_is_not_checked_never_zero(tmp_path, monkeypatch, mode):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "index").write_bytes(b"DIRC")
    (repo / "a.txt").write_text("a", encoding="utf-8")
    calls = _fake_git(monkeypatch, repo, FAILURES[mode])
    out = blast_radius.analyse(_git_rows(repo))
    sig = out["signals"]["git"]
    assert sig["status"] == "not_checked" and sig["findings"] == 0 and sig["reason"], sig
    assert "git" in out["unchecked_kinds"] and out["click_only"]                 # B2 fix A1: a click
    if mode == "lock_twice":
        assert sum("ls-files" in c for c in calls) == 2                          # one retry, then reported


def test_an_outer_repository_answering_is_not_checked(tmp_path, monkeypatch):
    """Cause (c): git answering for the outer repo (where a nested repo's
    files aren't in the index) must never read as "0 tracked"."""
    outer = tmp_path / "outer"
    repo = outer / "vendor" / "lib"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "index").write_bytes(b"DIRC")
    (repo / "a.txt").write_text("a", encoding="utf-8")
    _fake_git(monkeypatch, outer, lambda cmd: _P(out=b""))
    sig = blast_radius.analyse(_git_rows(repo))["signals"]["git"]
    assert sig["status"] == "not_checked" and "different repository" in sig["reason"]


def test_zero_tracked_only_when_git_accounted_for_every_file(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "index").write_bytes(b"DIRC")
    (repo / "a.txt").write_text("a", encoding="utf-8")
    _fake_git(monkeypatch, repo, lambda cmd: _P(out=b"a.txt\0" if "--others" in cmd else b""))
    sig = blast_radius.analyse(_git_rows(repo))["signals"]["git"]
    assert sig["status"] == "ok" and sig["findings"] == 0 and sig["repos"][0]["untracked"] == 1


def test_a_lock_that_clears_on_the_retry_is_fine(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "index").write_bytes(b"DIRC")
    (repo / "a.txt").write_text("a", encoding="utf-8")
    seen = []

    def ls(cmd):
        seen.append(cmd)
        if len(seen) == 1:
            return _P(rc=128, err=b"fatal: .git/index: Permission denied")
        return _P(out=b"a.txt\0" if "--cached" in cmd else b"")
    _fake_git(monkeypatch, repo, ls)
    sig = blast_radius.analyse(_git_rows(repo))["signals"]["git"]
    assert sig["status"] == "ok" and sig["findings"] == 1


def test_a_real_nested_repo_moved_whole_is_found(tmp_path):
    import shutil as _sh
    if not _sh.which("git"):
        pytest.skip("git isn't installed")
    from tests.test_blast_radius_b2 import _git
    site = tmp_path / "site"
    (site / "a.txt").parent.mkdir(parents=True)
    (site / "a.txt").write_text("a", encoding="utf-8")
    _git(str(site), "init", "-q")
    _git(str(site), "add", "-A")
    _git(str(site), "commit", "-q", "-m", "site")
    lib = site / "vendor" / "lib"
    lib.mkdir(parents=True)
    (lib / "lib.c").write_text("int x;", encoding="utf-8")
    _git(str(lib), "init", "-q")
    _git(str(lib), "add", "lib.c")
    _git(str(lib), "commit", "-q", "-m", "lib")
    (lib / "tmp.c").write_text("tmp", encoding="utf-8")
    from tests.test_blast_radius_b2 import _items
    rows = [{"n": 1, "decision": "asks", "tool": "move_file",
             "change": {"kind": "move", "source": str(lib), "path": str(site / "libs"), "items": _items(str(lib)),
                        "cross_volume": False, "source_kept": False}}]
    sig = blast_radius.analyse(rows)["signals"]["git"]
    assert sig["status"] == "ok" and sig["findings"] == 1, sig
    assert [(r["tracked"], r["untracked"]) for r in sig["repos"]] == [(1, 1)]


def _real_nested(tmp_path):
    from tests.test_blast_radius_b2 import _git, _items
    site = tmp_path / "site"
    site.mkdir()
    (site / "a.txt").write_text("a", encoding="utf-8")
    _git(str(site), "init", "-q")
    _git(str(site), "add", "-A")
    _git(str(site), "commit", "-q", "-m", "site")
    lib = site / "vendor" / "lib"
    lib.mkdir(parents=True)
    (lib / "lib.c").write_text("int x;", encoding="utf-8")
    _git(str(lib), "init", "-q")
    _git(str(lib), "add", "lib.c")
    _git(str(lib), "commit", "-q", "-m", "lib")
    (lib / "tmp.c").write_text("tmp", encoding="utf-8")
    rows = [{"n": 1, "decision": "asks", "tool": "move_file",
             "change": {"kind": "move", "source": str(lib), "path": str(site / "libs"), "items": _items(str(lib)),
                        "cross_volume": False, "source_kept": False}}]
    return lib, rows


@pytest.mark.parametrize("gone", ["HEAD", "index"])
def test_a_nested_repo_git_cant_read_for_a_moment_is_not_checked(tmp_path, gone):
    """The root cause: with the inner repo's HEAD unreadable, git's discovery
    fell back to the outer repo; with its index missing git reads it as empty.
    Both used to come out as "checked, 0 tracked"."""
    import shutil as _sh
    if not _sh.which("git"):
        pytest.skip("git isn't installed")
    lib, rows = _real_nested(tmp_path)
    p = lib / ".git" / gone
    p.rename(str(p) + ".away")
    try:
        sig = blast_radius.analyse(rows)["signals"]["git"]
    finally:
        os.rename(str(p) + ".away", p)
    assert sig["status"] == "not_checked" and sig["findings"] == 0, sig
    # git is pointed at this repository (--git-dir), so it can't fall back to the outer one
    assert ("not a git repository" if gone == "HEAD" else "index") in sig["reason"]
    assert blast_radius.analyse(rows)["signals"]["git"]["findings"] == 1          # and fine again afterwards


def test_a_brand_new_repo_with_no_commits_has_nothing_tracked(tmp_path):
    import shutil as _sh
    if not _sh.which("git"):
        pytest.skip("git isn't installed")
    from tests.test_blast_radius_b2 import _git
    repo = tmp_path / "fresh"
    repo.mkdir()
    (repo / "a.txt").write_text("a", encoding="utf-8")
    _git(str(repo), "init", "-q")
    assert not (repo / ".git" / "index").exists()
    sig = blast_radius.analyse(_git_rows(repo))["signals"]["git"]
    assert sig["status"] == "ok" and sig["findings"] == 0 and sig["repos"][0]["untracked"] == 1


def test_a_timeout_on_the_head_check_is_not_read_as_no_commits(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)                       # no index file
    (repo / "a.txt").write_text("a", encoding="utf-8")

    def run(cmd, **kw):
        if "--show-toplevel" in cmd:
            return _P(out=str(repo).replace("\\", "/").encode() + b"\n.git/index\n")
        if "--verify" in cmd:
            raise subprocess.TimeoutExpired(cmd, 0.1)
        return _P(out=b"")
    monkeypatch.setattr(blast_radius.subprocess, "run", run)
    sig = blast_radius.analyse(_git_rows(repo))["signals"]["git"]
    assert sig["status"] == "not_checked" and "timed out" in sig["reason"]


# A1 root cause: the open-files check (Restart Manager) and git ran on parallel
# threads; on a plan that moves a whole repo, the Restart Manager query on the
# repo's own .git files made git's reads of them fail for a moment.
def _timed_detectors(monkeypatch, of_seconds=0.3):
    spans = {}

    def open_files(rows, deadline):
        spans["open_files"] = [time.monotonic(), None]
        time.sleep(of_seconds)
        spans["open_files"][1] = time.monotonic()
        return {"items": [], "lines": [], "findings": 0, "checked": 1}

    def git(rows, deadline):
        spans["git"] = [time.monotonic(), time.monotonic()]
        return {"repos": [], "lines": [], "findings": 0}

    monkeypatch.setitem(blast_radius.DETECTORS, "open_files", open_files)
    monkeypatch.setitem(blast_radius.DETECTORS, "git", git)
    return spans


def _move_rows(tmp_path, with_git):
    items = [["", "dir", None], ["a.c", "file", 1]] + ([[".git", "dir", None], [".git\\HEAD", "file", 21]]
                                                       if with_git else [])
    return [{"n": 1, "tool": "move_file", "decision": "asks",
             "change": {"kind": "move", "source": str(tmp_path / "lib"), "path": str(tmp_path / "libs"),
                        "items": items}}]


def test_git_runs_after_the_open_files_check_when_the_plan_moves_git_files(tmp_path, monkeypatch):
    spans = _timed_detectors(monkeypatch)
    out = blast_radius.analyse(_move_rows(tmp_path, with_git=True))
    assert spans["git"][0] >= spans["open_files"][1]                # never at the same time
    assert out["signals"]["git"]["status"] == "ok"


def test_without_git_files_the_checks_still_run_side_by_side(tmp_path, monkeypatch):
    spans = _timed_detectors(monkeypatch)
    blast_radius.analyse(_move_rows(tmp_path, with_git=False))
    assert spans["git"][0] < spans["open_files"][1]                 # no extra wait for ordinary plans


def test_git_that_waited_too_long_is_not_checked(tmp_path, monkeypatch):
    _timed_detectors(monkeypatch, of_seconds=3.5)                    # the open-files check overruns
    sig = blast_radius.analyse(_move_rows(tmp_path, with_git=True))["signals"]["git"]
    assert sig["status"] == "not_checked" and sig["findings"] == 0
