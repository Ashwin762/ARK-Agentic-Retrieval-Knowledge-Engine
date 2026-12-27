"""Branch B3: rehearsal on a shadow copy (docs/proposal_branch.md section 3).

Everything runs on temp folders with the real file handlers; the Recycle
Bin is faked for the "real" runs (tests never touch the real bin). No model
calls. The full 500-plan match-rate run is marked slow (--run-slow); the
default suite runs 60 plans (ARK_REHEARSAL_PLANS overrides).
"""

import ast
import ctypes
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import time

import pytest

from app import card_view, file_ops, preview, rehearsal
from app.approval_manager import ApprovalChannelError
from tests.test_preview_r3 import plan_task, pstack  # noqa: F401  (fixture)
from tests.test_file_ops_s3 import fake_bin  # noqa: F401  (fixture)
from tests.test_system_control_s2 import desk  # noqa: F401  (fixture)
from tests.test_ledger_r1 import step  # noqa: F401
from tests.test_rewind_r2 import stack  # noqa: F401  (fixture)

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WINDOWS = sys.platform == "win32"
pytestmark = pytest.mark.skipif(not WINDOWS, reason="rehearsal needs Windows (sparse stubs, file IDs)")
STATS_DIR = os.path.join(REPO, "docs", "reliability")


# ═══ helpers ═════════════════════════════════════════════════════════════
def rows_for(steps):
    """Card rows the way build_preview makes them (each step's dry run on one
    overlay), plus {n: arguments}."""
    world = preview.World()
    rows, args = [], {}
    for i, (tool, a) in enumerate(steps, 1):
        args[i] = a
        if tool not in preview.DRY_RUNS:
            rows.append({"n": i, "tool": tool, "decision": "asks", "change": {"kind": "unpreviewable"}})
            continue
        try:
            ch = preview.dry_run(tool, a, world)
            decision = "asks"
        except preview.PreviewError as e:
            ch, decision = {"kind": "problem", "problem": str(e)}, "refused"
        if ch.get("kind") == "problem":
            decision = "refused"
        rows.append({"n": i, "tool": tool, "decision": decision, "change": {k: v for k, v in ch.items() if k != "stamps"}})
    return rows, args


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def is_sparse(path):
    return bool(os.lstat(path).st_file_attributes & rehearsal.FILE_ATTRIBUTE_SPARSE_FILE)


def tree(top, sparse_ok=False):
    """rel -> ("dir",) or ("file", size, sha256 or None for a sparse stub)."""
    out = {}
    for base, dirs, files in os.walk(top):
        for d in dirs:
            out[os.path.relpath(os.path.join(base, d), top)] = ("dir",)
        for f in files:
            p = os.path.join(base, f)
            out[os.path.relpath(p, top)] = ("file", os.path.getsize(p),
                                             None if (sparse_ok and is_sparse(p)) else sha(p))
    return out


def capture(root):
    """An on_shadow hook that records the shadow's tree under `root`."""
    seen = {}

    def hook(shadow, builder):
        top = shadow.to_shadow(str(root))
        seen["tree"] = tree(top, sparse_ok=True) if os.path.isdir(top) else {}
        seen["listed"] = set(builder.listed)
        seen["entries"] = builder.entries
        stubs = [os.path.join(b, f) for b, _, fs in os.walk(shadow.vol) for f in fs if is_sparse(os.path.join(b, f))]
        # NTFS keeps a tiny file's data inside its MFT record ("resident": no clusters), and
        # GetCompressedFileSizeW reports its size; anything bigger than a record must allocate 0
        seen["allocated"] = sum(rehearsal.allocated_bytes(p) for p in stubs if os.path.getsize(p) > 1024)
        seen["resident"] = sum(rehearsal.allocated_bytes(p) for p in stubs if os.path.getsize(p) <= 1024)
        seen["logical"] = sum(os.path.getsize(os.path.join(b, f)) for b, _, fs in os.walk(shadow.vol) for f in fs)
        seen["stub_sizes"] = sum(os.path.getsize(os.path.join(b, f)) for b, _, fs in os.walk(shadow.vol) for f in fs
                                 if is_sparse(os.path.join(b, f)))
        seen["links"] = [os.path.join(b, n) for b, ds, fs in os.walk(shadow.root) for n in ds + fs
                         if os.lstat(os.path.join(b, n)).st_file_attributes & rehearsal.FILE_ATTRIBUTE_REPARSE_POINT
                         or os.lstat(os.path.join(b, n)).st_nlink > 1]
        seen["root"] = shadow.root
    return seen, hook


def run_real(rows, args, src_root, dst_root):
    """Runs the plan for real (the same handlers, no sandbox) on a copy of the
    folder: paths under src_root are rebased onto dst_root. Stops at the
    first failure, like a real plan. Returns {n: ("ok", path) | ("error", msg)}."""
    out = {}

    def rebase(v):
        if isinstance(v, str) and os.path.normcase(v).startswith(os.path.normcase(str(src_root))):
            return str(dst_root) + v[len(str(src_root)):]
        return v
    for row in rows:
        n, tool = row["n"], row["tool"]
        if row["decision"] == "refused" or tool not in file_ops.REHEARSAL_HANDLERS:
            continue
        a = {k: rebase(v) for k, v in args[n].items()}
        try:
            res = file_ops.REHEARSAL_HANDLERS[tool](a)
            p = res.get("path")
            out[n] = ("ok", rehearsal.on_disk(p) if tool != "recycle_file" else p)
        except file_ops.FileOpError as e:
            out[n] = ("error", str(e))
            break
    return out


def compare_runs(res, seen, real, root, copy, original):
    """[] when the rehearsal and the real run agree (per step and on the tree)."""
    problems = []
    by_n = {s["n"]: s for s in res["steps"]}
    for n, (kind, val) in real.items():
        s = by_n.get(n, {})
        if kind == "error":
            if not s.get("error"):
                problems.append(f"step {n}: real run failed ({val}), rehearsal didn't ({s})")
            continue
        if s.get("error") or s.get("status") in ("not_rehearsed", "not_reached", "previewed_only"):
            problems.append(f"step {n}: real ok at {val}, rehearsal {s}")
            continue
        if val:
            want = os.path.relpath(val, str(copy))
            got = os.path.relpath(s["actual"], str(root)) if s.get("actual") else None
            if want != got:
                problems.append(f"step {n}: real {want!r} vs rehearsal {got!r}")
    rehearsed_ns = {s["n"] for s in res["steps"] if s.get("status") in ("match", "mismatch")}
    for n in rehearsed_ns - set(real):
        if not by_n[n].get("error"):
            problems.append(f"step {n}: rehearsed but the real run never reached it")
    if res["status"] in ("done",) and seen.get("tree") is not None:
        S, B = seen["tree"], tree(str(copy))
        for rel, v in S.items():
            b = B.get(rel)
            if b is None:
                problems.append(f"tree: {rel} only in the rehearsal")
            elif v[0] != b[0] or (v[0] == "file" and (v[1] != b[1] or (v[2] is not None and v[2] != b[2]))):
                problems.append(f"tree: {rel} differs: rehearsal {v} vs real {b}")
        for rel, b in B.items():
            if rel not in S and original.get(rel) != b:
                problems.append(f"tree: {rel} only in the real run (and not an untouched original)")
    return problems


def change_time(path):
    """NTFS ChangeTime (metadata change) via GetFileInformationByHandleEx."""
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                              wintypes.DWORD, wintypes.HANDLE]

    class Basic(ctypes.Structure):
        _fields_ = [("c", ctypes.c_longlong), ("a", ctypes.c_longlong), ("w", ctypes.c_longlong),
                    ("ch", ctypes.c_longlong), ("attrs", wintypes.DWORD)]
    h = k.CreateFileW(path, 0x80, 7, None, 3, 0x02000000, None)
    assert h not in (None, ctypes.c_void_p(-1).value)
    try:
        info = Basic()
        assert k.GetFileInformationByHandleEx(h, 0, ctypes.byref(info), ctypes.sizeof(info))
        return info.ch
    finally:
        k.CloseHandle(h)


def set_attr(path, flag):
    attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
    assert ctypes.windll.kernel32.SetFileAttributesW(str(path), attrs | flag)


def clear_attrs(top):
    for b, ds, fs in os.walk(top):
        for n in ds + fs:
            ctypes.windll.kernel32.SetFileAttributesW(os.path.join(b, n), 0x80)


@pytest.fixture
def work(tmp_path, fake_bin):
    w = tmp_path / "work"
    (w / "Docs").mkdir(parents=True)
    (w / "Empty").mkdir()
    for name in ("a.txt", "b.txt", "c.txt", "Docs/a.txt", "Docs/notes.md"):
        (w / name).write_text(f"content of {name}", encoding="utf-8")
    (w / "big.bin").write_bytes(os.urandom(64 * 1024))
    yield w
    clear_attrs(str(tmp_path))


def tidy_steps(w, n_moves=0):
    steps = [("create_folder", {"path": str(w / "Archive")}),
             ("move_file", {"source": str(w / "a.txt"), "destination": str(w / "Docs")}),
             ("copy_file", {"source": str(w / "b.txt"), "destination": str(w / "Archive")}),
             ("rename_file", {"path": str(w / "c.txt"), "new_name": "c-final.txt"}),
             ("recycle_file", {"path": str(w / "big.bin")}),
             ("create_file", {"path": str(w / "Docs" / "a.txt"), "text": "clash"})]
    return steps


# ═══ B1: the shadow and its protection ══════════════════════════════════
def test_the_shadow_root_is_inside_an_f6_root_no_tool_can_reach(monkeypatch):
    from app import path_safety
    from app.tool_registry import build_file_tools
    monkeypatch.delenv("ARK_REHEARSAL_ROOT", raising=False)
    root = rehearsal.rehearsal_root()
    local = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    assert os.path.normcase(root) == os.path.normcase(os.path.join(local, "ARK", "rehearsal"))
    inside = os.path.join(root, "task_x", "v", "C", "Users", "x", "a.txt")
    assert path_safety.is_path_hard_denied(inside)[0] and path_safety.is_path_hard_denied(root)[0]
    with pytest.raises(file_ops.FileOpError, match="protected"):
        file_ops.resolve(inside)
    tools = build_file_tools()
    assert {t.definition.name for t in tools} >= set(rehearsal.REHEARSABLE) | {"read_file"}
    for t in tools:
        for key in ("path", "source", "destination", "original_path"):
            args = {"path": "C:\\ok\\a.txt", "source": "C:\\ok\\a.txt", "destination": "C:\\ok\\b",
                    "original_path": "C:\\ok\\a.txt", "new_name": "x.txt", "text": "x"}
            args[key] = inside
            denied, why = t.definition.pre_permission_check(args)
            assert denied and "protected" in why, (t.definition.name, key)


def test_metadata_files_become_sparse_stubs_that_take_no_space(tmp_path):
    big = tmp_path / "big.iso"
    with open(big, "wb") as f:
        f.seek(300 * 1024 * 1024 - 1)       # a 300 MB file (sparse on the real side too: fast to make)
        f.write(b"\0")
    (tmp_path / "small.txt").write_text("hello", encoding="utf-8")
    set_attr(tmp_path / "small.txt", rehearsal.FILE_ATTRIBUTE_READONLY | rehearsal.FILE_ATTRIBUTE_HIDDEN)
    os.utime(tmp_path / "small.txt", ns=(1_600_000_000_000_000_000, 1_500_000_000_000_000_000))
    rows, args = rows_for([("create_folder", {"path": str(tmp_path / "Disc")}),
                           ("move_file", {"source": str(big), "destination": str(tmp_path / "Disc")}),
                           ("rename_file", {"path": str(tmp_path / "small.txt"), "new_name": "small-2.txt"})])
    seen, hook = capture(tmp_path)
    stub_info = {}

    def look(shadow, b):
        hook(shadow, b)
        p = shadow.to_shadow(str(tmp_path / "Disc" / "big.iso"))
        q = shadow.to_shadow(str(tmp_path / "small-2.txt"))
        stub_info.update(big_alloc=rehearsal.allocated_bytes(p), big_size=os.path.getsize(p), big_sparse=is_sparse(p),
                         small=os.lstat(q), small_sparse=is_sparse(q))
    res = rehearsal.rehearse(rows, args, "t-sparse", mode="always", on_shadow=look)
    assert res["status"] == "done" and res["mismatch"] == [], res
    assert stub_info["big_size"] == 300 * 1024 * 1024 and stub_info["big_sparse"] and stub_info["big_alloc"] == 0
    st = stub_info["small"]
    assert stub_info["small_sparse"] and st.st_size == 5 and st.st_mtime_ns == 1_500_000_000_000_000_000
    assert st.st_file_attributes & rehearsal.FILE_ATTRIBUTE_READONLY and st.st_file_attributes & rehearsal.FILE_ATTRIBUTE_HIDDEN
    assert seen["stub_sizes"] >= 300 * 1024 * 1024 and seen["allocated"] == 0 and seen["resident"] <= 1024
    assert seen["links"] == []
    _write_stat("sparse", {"stub_logical_bytes": seen["stub_sizes"], "nonresident_stub_allocated_bytes": seen["allocated"],
                           "resident_stub_bytes_in_mft": seen["resident"], "big_stub_allocated": stub_info["big_alloc"]})


def test_the_users_files_are_untouched_and_nothing_links_to_them(work):
    files = [work / "a.txt", work / "b.txt", work / "c.txt", work / "big.bin", work / "Docs" / "a.txt"]
    before = {str(p): (os.stat(p).st_nlink, change_time(str(p)), sha(p), os.stat(p).st_mtime_ns) for p in files}
    rows, args = rows_for(tidy_steps(work))
    seen, hook = capture(work)
    res = rehearsal.rehearse(rows, args, "t-untouched", mode="always", on_shadow=hook)
    assert res["status"] == "done" and res["copied_bytes"] > 0, res
    after = {str(p): (os.stat(p).st_nlink, change_time(str(p)), sha(p), os.stat(p).st_mtime_ns) for p in files}
    assert after == before                                   # link count, change time, content, write time
    assert all(v[0] == 1 for v in after.values())
    assert seen["links"] == []                               # no hard links, symlinks or junctions in the shadow
    assert sorted(os.listdir(work)) == ["Docs", "Empty", "a.txt", "b.txt", "big.bin", "c.txt"]
    assert not os.path.exists(seen["root"])                  # the shadow is gone


def test_a_junction_in_the_real_tree_is_never_followed(tmp_path, fake_bin):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("s", encoding="utf-8")
    w = tmp_path / "w"
    w.mkdir()
    (w / "a.txt").write_text("a", encoding="utf-8")
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(w / "link"), str(outside)], capture_output=True, timeout=30)
    if r.returncode:
        pytest.skip("couldn't make a junction here")
    rows, args = rows_for([("create_folder", {"path": str(w / "New")}),
                           ("recycle_file", {"path": str(w / "a.txt")})])
    seen, hook = capture(w)
    res = rehearsal.rehearse(rows, args, "t-junction", mode="always", on_shadow=hook)
    assert res["status"] == "done", res
    assert seen["tree"].get("link") == ("dir",) and "link\\secret.txt" not in seen["tree"]   # a plain empty folder
    assert seen["links"] == []
    assert (outside / "secret.txt").exists() and (w / "a.txt").exists()


def test_the_guard_refuses_any_path_outside_the_shadow(tmp_path):
    shadow = rehearsal.Shadow("t-guard")
    try:
        token = file_ops._SANDBOX.set(shadow)
        try:
            with pytest.raises(file_ops.FileOpError, match="Rehearsal guard"):
                file_ops.resolve(str(tmp_path / "x.txt"))
            ok = shadow.to_shadow(str(tmp_path / "x.txt"))
            assert file_ops.resolve(ok) == os.path.realpath(ok)
            # a junction INSIDE the shadow that points out of it: resolved, then refused
            os.makedirs(os.path.dirname(ok), exist_ok=True)
            (tmp_path / "out").mkdir()
            jl = os.path.join(os.path.dirname(ok), "jl")
            r = subprocess.run(["cmd", "/c", "mklink", "/J", jl, str(tmp_path / "out")], capture_output=True, timeout=30)
            if not r.returncode:
                with pytest.raises(file_ops.FileOpError, match="Rehearsal guard"):
                    file_ops.resolve(os.path.join(jl, "y.txt"))
                with pytest.raises(file_ops.FileOpError, match="Rehearsal guard"):
                    file_ops.create_file({"path": os.path.join(jl, "y.txt"), "text": "x"})
                assert not (tmp_path / "out" / "y.txt").exists()
                os.rmdir(jl)
        finally:
            file_ops._SANDBOX.reset(token)
        assert file_ops.sandbox() is None
    finally:
        rehearsal._remove_tree(shadow.root)


# ═══ B2: real handlers, shadow bin, no side effects ═════════════════════
def test_real_runs_still_use_the_real_recycle_bin(work, fake_bin):
    rows, args = rows_for([("recycle_file", {"path": str(work / "a.txt")}),
                           ("recycle_file", {"path": str(work / "b.txt")})])
    res = rehearsal.rehearse(rows, args, "t-bin", mode="always")
    assert res["status"] == "done" and res["changes"]["recycled"] == 2, res
    assert fake_bin.shell_deletes == []                       # the rehearsal never called the bin backend
    assert (work / "a.txt").exists() and (work / "b.txt").exists()
    file_ops.recycle_file({"path": str(work / "a.txt")})      # a real run, right after: the real backend
    assert fake_bin.shell_deletes == [str(work / "a.txt")] and not (work / "a.txt").exists()
    assert file_ops.sandbox() is None


def test_rehearsal_writes_no_audit_journal_ledger_or_approvals(work, tmp_path, monkeypatch):
    from app import activity_log, execution_boundary, undo_journal
    journal = tmp_path / "journal.json"
    audit = tmp_path / "audit.json"
    monkeypatch.setenv("ARK_UNDO_JOURNAL", str(journal))
    monkeypatch.setattr(activity_log, "LOG_PATH", str(audit))

    def never(*a, **k):
        raise AssertionError("rehearsal reached the Execution Boundary")
    monkeypatch.setattr(execution_boundary.ExecutionBoundary, "execute", never)
    calls = []
    monkeypatch.setattr(activity_log, "log_action", lambda *a, **k: calls.append("audit"))
    monkeypatch.setattr(undo_journal, "record", lambda *a, **k: calls.append("journal"), raising=False)
    from app import approval_manager
    monkeypatch.setattr(approval_manager.ApprovalManager, "create_request",
                        lambda *a, **k: calls.append("approval"))
    rows, args = rows_for(tidy_steps(work))
    res = rehearsal.rehearse(rows, args, "t-pure", mode="always")
    assert res["status"] == "done" and res["mismatch"] == [], res
    assert calls == [] and not journal.exists() and not audit.exists()


def test_the_tree_diff_follows_file_ids_not_names(work):
    # swap two names: by name nothing changed, by file ID both files were renamed
    rows, args = rows_for([("rename_file", {"path": str(work / "a.txt"), "new_name": "t.txt"}),
                           ("rename_file", {"path": str(work / "b.txt"), "new_name": "a.txt"}),
                           ("rename_file", {"path": str(work / "t.txt"), "new_name": "b.txt"}),
                           ("move_file", {"source": str(work / "c.txt"), "destination": str(work / "Docs")}),
                           ("recycle_file", {"path": str(work / "Docs" / "notes.md")})])
    res = rehearsal.rehearse(rows, args, "t-ids", mode="always")
    assert res["status"] == "done" and res["mismatch"] == [], res
    assert res["changes"] == {"added": 0, "moved": 1, "renamed": 2, "recycled": 1}
    v = rehearsal.view(res)
    marks = {n["path"]: (n["mark"], n["from"]) for n in v["nodes"] if n["mark"]}
    assert marks == {"a.txt": ("renamed", "b.txt"), "b.txt": ("renamed", "a.txt"), "Docs/c.txt": ("moved", "c.txt")}
    assert v["recycled"] == ["Docs/notes.md"]


def test_the_result_goes_into_the_cards_hashed_arguments(pstack, monkeypatch):
    s, w = pstack, pstack["work"]
    steps = [step("create_folder", path=str(w / "Docs")),
             step("move_file", source=str(w / "a.txt"), destination=str(w / "Docs")),
             step("recycle_file", path=str(w / "c.txt"))]
    task = plan_task(s, "tidy with a recycle", steps)
    req = s["mgr"].get_request(task.pending_approval_id)
    reh = req.arguments["rehearsal"]
    assert reh["status"] == "done" and reh["rehearsed"] == 3 and reh["mismatch"] == [], reh
    assert req.tool_name == "approve_plan"                    # matched: no click forced by the rehearsal
    v = card_view.build(req.to_dict())
    assert v["result"]["status"].startswith("Rehearsed all 3 file steps") and v["result"]["nodes"]
    # same steps, a different rehearsal -> a different approval hash
    monkeypatch.setattr(rehearsal, "current_mode", lambda: "never")
    task2 = plan_task(s, "tidy with a recycle, not rehearsed", steps)
    req2 = s["mgr"].get_request(task2.pending_approval_id)
    assert req2.arguments["rehearsal"]["status"] == "off" and req2.arguments["digest"] == req.arguments["digest"]
    assert req2.action_hash != req.action_hash
    assert card_view.build(req2.to_dict())["result"]["status"] == "Not rehearsed (turned off in Settings)."


# ═══ B4: mismatch -> yellow banner, step by step only ═══════════════════
def test_a_mismatch_shows_the_banner_and_refuses_the_one_click_card(pstack):
    s, w = pstack, pstack["work"]
    (w / "Docs").mkdir()
    # Windows strips a trailing dot: the preview says "final.", the real handler makes "final"
    steps = [step("rename_file", path=str(w / "a.txt"), new_name="final."),
             step("move_file", source=str(w / "b.txt"), destination=str(w / "Docs")),
             step("recycle_file", path=str(w / "c.txt"))]
    task = plan_task(s, "rename with a trailing dot", steps)
    req = s["mgr"].get_request(task.pending_approval_id)
    reh = req.arguments["rehearsal"]
    assert reh["mismatch"] == [1] and reh["click_only"], reh
    assert reh["steps"][0]["actual"].endswith("\\final") and req.arguments["steps"][0]["change"]["path"].endswith("final.")
    assert req.tool_name == "approve_plan_click"
    with pytest.raises(ApprovalChannelError):
        s["mgr"].approve(task.pending_approval_id, channel="voice")
    v = card_view.build(req.to_dict())
    assert v["result"]["banner"].startswith("The rehearsal disagrees with the preview on step 1.")
    assert v["step_by_step"] and v["approve_label"] == "Approve step by step"
    assert v["needs_click"] == "Needs a click: the rehearsal disagreed with the preview."
    assert "final" in v["result"]["mismatches"][0]
    # names in quotes (the trailing dot is the whole difference); the step row keeps the dot
    assert v["result"]["mismatches"][0] == 'Step 1 ended at "final" in the rehearsal; the preview said "final.".'
    assert v["steps"][0]["after"] == "final."
    # the one-click approval doesn't approve the steps: each asks on its own, nothing runs before
    s["mgr"].approve(task.pending_approval_id, channel="click")
    nxt = s["host"].resume_task(task.task_id, task.pending_approval_id)
    assert nxt.status.value == "waiting_for_approval"
    first = s["mgr"].get_request(nxt.pending_approval_id)
    assert first.tool_name == "rename_file" and (w / "a.txt").exists() and (w / "b.txt").exists()
    inner = [r for r in s["mgr"].list_requests(task_id=task.task_id) if r.tool_name not in card_view.PLAN_TOOLS]
    assert [r.tool_name for r in inner] == ["rename_file"]   # no approvals were made for the plan's steps
    for _ in range(4):                                       # step by step: each one approved on its own
        if nxt.status.value != "waiting_for_approval":
            break
        s["mgr"].approve(nxt.pending_approval_id, channel="click")
        nxt = s["host"].resume_task(task.task_id, nxt.pending_approval_id)
    assert nxt.status.value == "completed", nxt.error
    assert (w / "final").exists() and (w / "Docs" / "b.txt").exists()
    from ark.assistant.overlay import format_card_view
    text = format_card_view(v)
    assert text["banner"].startswith("The rehearsal disagrees") and text["approve"] == "Approve step by step"


# ═══ B5: when it runs ═══════════════════════════════════════════════════
def _rows(n, recycle=False, cross=False):
    rows = [{"n": i, "tool": "move_file", "decision": "asks",
             "change": {"kind": "move", "source": f"C:\\w\\{i}.txt", "path": f"C:\\w\\d\\{i}.txt", "items": [["", "file", 1]],
                        "cross_volume": cross and i == 1}} for i in range(1, n + 1)]
    if recycle:
        rows[-1] = {"n": n, "tool": "recycle_file", "decision": "asks",
                    "change": {"kind": "recycle", "path": "C:\\w\\x.txt", "eligible": True, "items": [["", "file", 1]]}}
    return rows


def test_the_default_rule_and_the_three_settings():
    assert rehearsal.wanted(_rows(9), "automatic") == (False, "a short plan with no recycle or move to another drive")
    assert rehearsal.wanted(_rows(10), "automatic") == (True, "10 steps")
    assert rehearsal.wanted(_rows(2, recycle=True), "automatic") == (True, "a step recycles")
    assert rehearsal.wanted(_rows(2, cross=True), "automatic") == (True, "a step moves to another drive")
    assert rehearsal.wanted(_rows(2), "always") == (True, "always (Settings)")
    assert rehearsal.wanted(_rows(30, recycle=True), "never") == (False, "turned off in Settings")
    win = [{"n": 1, "tool": "move_window", "decision": "asks", "change": {"kind": "window"}}] * 12
    assert rehearsal.wanted(win, "always") == (False, "no file steps")
    off = rehearsal.rehearse(_rows(12), {}, "t-never", mode="never")
    assert off["status"] == "off" and not off["click_only"]
    assert rehearsal.view(off)["status"] == "Not rehearsed (turned off in Settings)."
    small = rehearsal.rehearse(_rows(3), {}, "t-small", mode="automatic")
    assert small["status"] == "not_needed" and rehearsal.view(small)["status"].startswith("Not rehearsed (Automatic")


def test_the_setting_is_stored_with_the_others_default_automatic(tmp_path, monkeypatch):
    from app import app_settings
    monkeypatch.setenv("ARK_SETTINGS_FILE", str(tmp_path / "settings.json"))
    assert app_settings.get_rehearse_mode() == "automatic"
    app_settings.save_app_settings({"first_run_complete": True})
    assert app_settings.set_rehearse_mode("never") == "never" and app_settings.get_rehearse_mode() == "never"
    data = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert data["rehearse_plans"] == "never" and data["first_run_complete"] is True      # next to the other settings
    with pytest.raises(app_settings.SettingsError):
        app_settings.set_rehearse_mode("sometimes")
    assert app_settings.load_app_settings()["first_run_complete"] is True


def test_the_settings_route_needs_arks_own_window(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api import settings_api
    from tests.test_ledger_r1 import WINDOW
    monkeypatch.setenv("ARK_SETTINGS_FILE", str(tmp_path / "settings.json"))
    app = FastAPI()
    app.include_router(settings_api.router)
    c = TestClient(app)
    assert c.put("/api/v1/settings/rehearsal", json={"mode": "never"}).status_code == 400
    assert c.put("/api/v1/settings/rehearsal", headers={"X-ARK-Settings": "1"}, json={"mode": "never"}).status_code == 403
    assert c.put("/api/v1/settings/rehearsal", headers=WINDOW, json={"mode": "maybe"}).status_code == 400
    r = c.put("/api/v1/settings/rehearsal", headers=WINDOW, json={"mode": "always"})
    assert r.status_code == 200 and r.json() == {"rehearse_plans": "always"}
    src = open(os.path.join(REPO, "frontend", "src", "components", "settings", "AppSettingsWindow.tsx"), encoding="utf-8").read()
    assert "Rehearse plans before showing them" in src and all(m in src for m in ('"automatic"', '"always"', '"never"'))


def test_automatic_through_the_runtime(pstack, monkeypatch):
    s, w = pstack, pstack["work"]
    small = plan_task(s, "two moves", [step("create_folder", path=str(w / "D")),
                                       step("move_file", source=str(w / "a.txt"), destination=str(w / "D"))])
    reh = s["mgr"].get_request(small.pending_approval_id).arguments["rehearsal"]
    assert reh["status"] == "not_needed"
    for i in range(10):
        (w / f"f{i}.txt").write_text(str(i), encoding="utf-8")
    big = plan_task(s, "ten moves", [step("create_folder", path=str(w / "E"))]
                    + [step("move_file", source=str(w / f"f{i}.txt"), destination=str(w / "E")) for i in range(9)])
    reh = s["mgr"].get_request(big.pending_approval_id).arguments["rehearsal"]
    assert reh["status"] == "done" and reh["rehearsed"] == 10 and reh["mismatch"] == []
    monkeypatch.setattr(rehearsal, "current_mode", lambda: "always")
    forced = plan_task(s, "two moves again", [step("create_folder", path=str(w / "F")),
                                              step("move_file", source=str(w / "b.txt"), destination=str(w / "F"))])
    assert s["mgr"].get_request(forced.pending_approval_id).arguments["rehearsal"]["status"] == "done"


# ═══ B6: caps and what can't be rehearsed ═══════════════════════════════
def _many(w, n):
    (w / "In").mkdir(exist_ok=True)
    (w / "Out").mkdir(exist_ok=True)
    for i in range(n):
        (w / "In" / f"f{i:02}.txt").write_text(str(i) * 50, encoding="utf-8")
    first = [("move_file", {"source": str(w / "In" / f"f{i:02}.txt"), "destination": str(w / "Out")})
             for i in range(n // 2)]
    (w / "In2").mkdir(exist_ok=True)
    for i in range(n):
        (w / "In2" / f"g{i:02}.txt").write_text(str(i) * 50, encoding="utf-8")
    second = [("move_file", {"source": str(w / "In2" / f"g{i:02}.txt"), "destination": str(w / "Out")})
              for i in range(n // 2)]
    return first + second


def test_over_the_entry_cap_it_rehearses_up_to_it(work, monkeypatch):
    rows, args = rows_for(_many(work, 12))
    seen, hook = capture(work)
    full = rehearsal.rehearse(rows, args, "t-cap-full", mode="always", on_shadow=hook)
    assert full["status"] == "done" and full["rehearsed"] == 12
    monkeypatch.setattr(rehearsal, "MAX_ENTRIES", seen["entries"] - 3)     # In2 no longer fits
    res = rehearsal.rehearse(rows, args, "t-cap", mode="always")
    assert res["status"] == "partial" and res["cap"] == "entries" and res["click_only"]
    assert res["rehearsed"] == 6 and res["of"] == 12
    assert [s["status"] for s in res["steps"]] == ["match"] * 6 + ["not_rehearsed"] * 6
    v = rehearsal.view(res)
    assert v["status"].startswith("Rehearsed 6 of 12 file steps (stopped at the") and "needs a click" in v["status"]
    assert v["lines"] == ["Not rehearsed: steps 7–12."]


def test_over_the_copy_cap_and_the_time_cap(work, monkeypatch):
    (work / "m1.bin").write_bytes(os.urandom(1024 * 1024))
    (work / "m2.bin").write_bytes(os.urandom(1024 * 1024))
    rows, args = rows_for([("copy_file", {"source": str(work / "m1.bin"), "destination": str(work / "Docs")}),
                           ("copy_file", {"source": str(work / "m2.bin"), "destination": str(work / "Docs")})])
    monkeypatch.setattr(rehearsal, "MAX_COPY_BYTES", 1536 * 1024)
    res = rehearsal.rehearse(rows, args, "t-bytes", mode="always")
    assert res["cap"] == "bytes" and res["rehearsed"] == 1 and res["click_only"] and res["copied_bytes"] == 1024 * 1024
    timed = rehearsal.rehearse(rows, args, "t-time", mode="always", time_cap=0.0)
    assert timed["cap"] == "time" and timed["rehearsed"] == 0 and timed["status"] == "partial" and timed["click_only"]
    assert not os.listdir(rehearsal.rehearsal_root()) or all(
        not n.startswith("t-") for n in os.listdir(rehearsal.rehearsal_root()))


def test_a_cap_through_the_runtime_makes_the_card_click_only(pstack, monkeypatch):
    s, w = pstack, pstack["work"]
    monkeypatch.setattr(rehearsal, "TIME_CAP_SECONDS", 0.0)
    task = plan_task(s, "tidy, out of time", [step("move_file", source=str(w / "a.txt"), destination=str(w / "sub")),
                                              step("recycle_file", path=str(w / "c.txt"))])
    req = s["mgr"].get_request(task.pending_approval_id)
    assert req.arguments["rehearsal"]["cap"] == "time" and req.tool_name == "approve_plan_click"
    with pytest.raises(ApprovalChannelError):
        s["mgr"].approve(task.pending_approval_id, channel="voice")
    v = card_view.build(req.to_dict())
    assert v["needs_click"] == "Needs a click: not every step could be rehearsed." and v["risk"] == "medium"


def test_what_cant_be_rehearsed_is_previewed_only(work, monkeypatch):
    rows, args = rows_for([("move_file", {"source": str(work / "a.txt"), "destination": str(work / "Docs")}),
                           ("recycle_file", {"path": str(work / "b.txt")})])
    window = {"n": 2, "tool": "move_window", "decision": "asks", "change": {"kind": "window"}}
    denied_rows, denied_args = rows_for([("move_file", {"source": "C:\\Windows\\win.ini", "destination": str(work)})])
    later = dict(rows[1], n=4, decided_after=3)
    rows2 = [rows[0], window, dict(denied_rows[0], n=3), later]
    args2 = {1: args[1], 2: {"process_image": "notepad.exe", "x": 1, "y": 1}, 3: denied_args[1], 4: args[2]}
    res = rehearsal.rehearse(rows2, args2, "t-cant", mode="always")
    st = {s["n"]: s["status"] for s in res["steps"]}
    assert st == {1: "match", 2: "previewed_only", 3: "refused", 4: "not_rehearsed"}, res["steps"]
    assert "decided after step 3" in res["steps"][3]["why"] and not res["click_only"]
    v = rehearsal.view(res)
    assert "Previewed only: step 2." in v["lines"] and "Not rehearsed: step 4." in v["lines"]
    # a drive ARK can't probe (network / removable): previewed only
    monkeypatch.setattr(file_ops, "_drive_type", lambda root: file_ops.DRIVE_REMOVABLE)
    res = rehearsal.rehearse(rows[:1], {1: args[1]}, "t-usb", mode="always")
    assert res["steps"][0]["status"] == "previewed_only" and "can't probe" in res["steps"][0]["why"]


def test_a_cloud_placeholder_is_never_read(work, monkeypatch):
    ph = work / "cloud.docx"
    ph.write_bytes(b"pretend this is only in the cloud" * 100)
    set_attr(ph, rehearsal.FILE_ATTRIBUTE_OFFLINE)
    assert os.lstat(ph).st_file_attributes & rehearsal.FILE_ATTRIBUTE_OFFLINE
    opened = []
    real_open = open

    def spy_open(path, *a, **k):
        if os.path.normcase(str(path)) == os.path.normcase(str(ph)):
            opened.append(path)
            raise AssertionError("the placeholder was opened")
        return real_open(path, *a, **k)
    monkeypatch.setattr(rehearsal, "_read_real", lambda p: (opened.append(p), real_open(p, "rb"))[1])
    monkeypatch.setattr("builtins.open", spy_open)
    # a move only needs a stub: rehearsed; a copy needs the bytes: not rehearsed
    steps = [("move_file", {"source": str(ph), "destination": str(work / "Docs")}),
             ("copy_file", {"source": str(work / "Docs" / "cloud.docx"), "destination": str(work)})]
    world = preview.World()
    rows = []
    for i, (t, a) in enumerate(steps, 1):        # the card rows, made without reading the file
        if t == "move_file":
            ch = {"kind": "move", "source": str(ph), "path": str(work / "Docs" / "cloud.docx"),
                  "items": [["", "file", os.path.getsize(ph)]], "cross_volume": False, "source_kept": False}
        else:
            ch = {"kind": "copy", "source": str(work / "Docs" / "cloud.docx"), "path": str(work / "cloud.docx"),
                  "items": [["", "file", os.path.getsize(ph)]]}
        rows.append({"n": i, "tool": t, "decision": "asks", "change": ch})
    res = rehearsal.rehearse(rows, {1: steps[0][1], 2: steps[1][1]}, "t-cloud", mode="always")
    assert opened == [], opened
    assert [s["status"] for s in res["steps"]] == ["match", "not_rehearsed"], res
    assert "cloud placeholder" in res["steps"][1]["why"]


# ═══ B7: cleanup ════════════════════════════════════════════════════════
def test_the_shadow_is_removed_after_success_error_and_timeout(work, monkeypatch):
    root = rehearsal.rehearsal_root()
    rows, args = rows_for(tidy_steps(work))

    def left():
        return [n for n in (os.listdir(root) if os.path.isdir(root) else []) if n.startswith("t-clean")]
    rehearsal.rehearse(rows, args, "t-clean-ok", mode="always")
    assert left() == []
    monkeypatch.setattr(rehearsal, "tree_diff", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    res = rehearsal.rehearse(rows, args, "t-clean-err", mode="always")
    assert res["status"] == "failed" and "boom" in res["why"] and res["click_only"] and left() == []
    assert rehearsal.view(res)["status"].startswith("The rehearsal couldn't finish")
    monkeypatch.undo()
    res = rehearsal.rehearse(rows, args, "t-clean-time", mode="always", time_cap=0.0)
    assert res["cap"] == "time" and left() == []


def test_cleanup_refuses_anything_outside_the_shadow_root(tmp_path):
    keep = tmp_path / "keep"
    keep.mkdir()
    (keep / "x.txt").write_text("x", encoding="utf-8")
    with pytest.raises(rehearsal.GuardError):
        rehearsal._remove_tree(str(keep))
    with pytest.raises(rehearsal.GuardError):
        rehearsal._remove_tree(rehearsal.rehearsal_root())            # not the root itself either
    with pytest.raises(rehearsal.GuardError):
        rehearsal._remove_tree(os.path.join(rehearsal.rehearsal_root(), "..", "elsewhere"))
    assert (keep / "x.txt").exists()


def test_stale_shadows_older_than_a_day_are_removed_at_startup(tmp_path):
    root = rehearsal.rehearsal_root()
    os.makedirs(root, exist_ok=True)
    old, fresh = os.path.join(root, "t-old"), os.path.join(root, "t-fresh")
    os.makedirs(os.path.join(old, "v", "C"))
    os.makedirs(fresh)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious.txt").write_text("p", encoding="utf-8")
    r = subprocess.run(["cmd", "/c", "mklink", "/J", os.path.join(old, "v", "C", "j"), str(outside)],
                       capture_output=True, timeout=30)
    ro = os.path.join(old, "v", "C", "ro.txt")
    with open(ro, "w") as f:
        f.write("r")
    set_attr(ro, rehearsal.FILE_ATTRIBUTE_READONLY)
    t = time.time() - 25 * 3600
    os.utime(old, (t, t))
    removed = rehearsal.cleanup_stale()
    assert old in removed and not os.path.exists(old) and os.path.exists(fresh)
    assert (outside / "precious.txt").exists()                        # a junction inside isn't followed
    rehearsal._remove_tree(fresh)
    src = open(os.path.join(REPO, "api", "main.py"), encoding="utf-8").read()
    assert "rehearsal.cleanup_stale()" in src
    assert r is not None


# ═══ B8: with cherry-pick and blast radius ══════════════════════════════
def test_a_cherry_picked_subset_is_rehearsed_again(pstack):
    s, w = pstack, pstack["work"]
    for i in range(8):
        (w / f"f{i}.txt").write_text(str(i), encoding="utf-8")
    steps = [step("create_folder", path=str(w / "Box"))] + \
        [step("move_file", source=str(w / f"f{i}.txt"), destination=str(w / "Box")) for i in range(8)] + \
        [step("recycle_file", path=str(w / "c.txt"))]
    task = plan_task(s, "tidy ten", steps)
    req = s["mgr"].get_request(task.pending_approval_id)
    assert req.arguments["rehearsal"]["rehearsed"] == 10 and "blast" in req.arguments
    out = s["host"].select_plan_steps(task.pending_approval_id, [1, 2, 3, 10], req.arguments["digest"], "click")
    new = s["mgr"].get_request(out["approval_id"])
    reh = new.arguments["rehearsal"]
    assert reh["of"] == 4 and reh["rehearsed"] == 4 and reh["mismatch"] == [] and "blast" in new.arguments
    assert [x["n"] for x in reh["steps"]] == [1, 2, 3, 10]                 # the numbers the user saw
    assert out["approved"] and out["changes"] == []


def test_a_new_mismatch_in_the_subset_is_a_change_and_click_only(pstack, monkeypatch):
    s, w = pstack, pstack["work"]
    steps = [step("create_folder", path=str(w / "Box")),
             step("move_file", source=str(w / "a.txt"), destination=str(w / "Box")),
             step("move_file", source=str(w / "b.txt"), destination=str(w / "Box")),
             step("recycle_file", path=str(w / "c.txt"))]
    task = plan_task(s, "tidy four again", steps)
    req = s["mgr"].get_request(task.pending_approval_id)
    assert req.arguments["rehearsal"]["mismatch"] == [] and req.tool_name == "approve_plan"
    real_compare = rehearsal.compare
    monkeypatch.setattr(rehearsal, "compare", lambda row, actual: (
        "Step 2 ended somewhere else." if row.get("n") == 2 else real_compare(row, actual)))
    out = s["host"].select_plan_steps(task.pending_approval_id, [1, 2, 4], req.arguments["digest"], "click")
    assert not out["approved"]
    assert "New since the full card: Step 2 ended somewhere else." in out["changes"]
    new = s["mgr"].get_request(out["approval_id"])
    assert new.arguments["rehearsal"]["mismatch"] == [2] and new.tool_name == "approve_plan_click"


def test_a_subset_that_hits_a_cap_is_click_only(pstack, monkeypatch):
    s, w = pstack, pstack["work"]
    steps = [step("create_folder", path=str(w / "Box")),
             step("move_file", source=str(w / "a.txt"), destination=str(w / "Box")),
             step("move_file", source=str(w / "b.txt"), destination=str(w / "Box")),
             step("recycle_file", path=str(w / "c.txt"))]
    task = plan_task(s, "tidy four", steps)
    req = s["mgr"].get_request(task.pending_approval_id)
    assert req.tool_name == "approve_plan"
    monkeypatch.setattr(rehearsal, "TIME_CAP_SECONDS", 0.0)
    out = s["host"].select_plan_steps(task.pending_approval_id, [1, 2, 4], req.arguments["digest"], "click")
    new = s["mgr"].get_request(out["approval_id"])
    assert new.arguments["rehearsal"]["cap"] == "time" and new.tool_name == "approve_plan_click"


# ═══ B9: the UI ═════════════════════════════════════════════════════════
def test_the_result_panel_on_planCard_and_the_overlay(work):
    from ark.assistant.overlay import format_card_view
    rows, args = rows_for(tidy_steps(work))
    res = rehearsal.rehearse(rows, args, "t-ui", mode="always")
    v = card_view._plan_view({"steps": rows, "rehearsal": res, "digest": "x", "max_risk": "medium"}, False)
    r = v["result"]
    assert r["title"] == "Result" and r["summary"] == "2 added, 1 moved, 1 renamed, 1 recycled"
    dirs = {n["path"]: n for n in r["nodes"] if n["kind"] == "dir"}
    assert dirs["Docs"]["files"] == 4 and dirs["Archive"]["mark"] == "added"
    assert {n["path"]: n["mark_text"] for n in r["nodes"] if n["mark"]} == {
        "Archive": "new", "Archive/b.txt": "new", "Docs/a (2).txt": "moved here", "Docs/a (3).txt": "new",
        "c-final.txt": "renamed"}
    assert r["recycled"] == ["big.bin"]
    collapsed = format_card_view(v)["result"]
    expanded = format_card_view(v, expanded=True)["result"]
    assert collapsed.startswith("Result (2 added, 1 moved, 1 renamed, 1 recycled):")
    assert "[Docs] (4 files)" in collapsed and "Docs/a (2).txt  <moved here>  (was a.txt)" in collapsed
    assert "  a (2).txt  <moved here>" in expanded and "Recycle Bin: 1 item(s): big.bin" in expanded
    assert "{" not in collapsed + expanded and "'" not in collapsed + expanded
    src = open(os.path.join(REPO, "frontend", "src", "components", "PlanCard.tsx"), encoding="utf-8").read()
    assert 'data-section="result"' in src and "plan-rehearsal-banner" in src and "JSON.stringify" not in src
    assert "aria-expanded" in src and "plan-tree-toggle" in src


# ═══ purity ═════════════════════════════════════════════════════════════
def test_rehearsal_is_pure_by_construction():
    src = open(os.path.join(REPO, "app", "rehearsal.py"), encoding="utf-8").read()
    tree_ = ast.parse(src)
    imported = set()
    for node in ast.walk(tree_):
        if isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
            imported |= {f"{node.module}.{a.name}" for a in node.names}
    banned = ("win32com", "pythoncom", "send2trash", "shell", "execution_boundary", "activity_log", "undo_journal",
              "ledger", "approval_manager", "notification", "subprocess", "winshell")
    assert not [m for m in imported if any(b in m for b in banned)], imported
    assert "shell32" not in src and "SHFileOperation" not in src and "IFileOperation" not in src
    # every call that removes, renames or copies with os/shutil lives in a function that guards its paths
    allowed = {"_remove_tree": "_inside", "recycle": "check_path", "_try_block_clone": "_inside",
               "cleanup_stale": "_remove_tree", "_upgrade": "check_path"}
    writers = {"remove", "unlink", "rename", "replace", "rmtree", "move", "copy", "copy2", "copyfile", "copytree",
               "rmdir", "removedirs", "renames"}

    def functions(t):
        for node in ast.walk(t):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield node
    found = {}
    for fn in functions(tree_):
        for node in ast.walk(fn):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in writers \
                    and isinstance(node.func.value, ast.Name) and node.func.value.id in ("os", "shutil"):
                found.setdefault(fn.name, set()).add(node.func.attr)
    assert set(found) <= set(allowed), found
    for name in found:
        fn_src = ast.get_source_segment(src, next(f for f in functions(tree_) if f.name == name))
        assert allowed[name] in fn_src, name
    # opening a user's file happens in exactly one read-only place
    assert src.count("open(path, \"rb\")") == 1 and "def _read_real" in src
    linkers = [n for n in ast.walk(tree_) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
               and n.func.attr in ("link", "symlink", "CreateHardLinkW", "CreateSymbolicLinkW")]
    assert linkers == [] and "CreateHardLink" not in src and "CreateSymbolicLink" not in src and "mklink" not in src


# ═══ seeded edge cases (rehearsal vs a real run on a copy) ══════════════
EDGE = {}


def _edge(name, w, steps, copy_dir, fake):
    rows, args = rows_for(steps)
    original = tree(str(w))
    shutil.copytree(w, copy_dir, copy_function=shutil.copy2)
    seen, hook = capture(w)
    res = rehearsal.rehearse(rows, args, f"t-edge-{name}", mode="always", on_shadow=hook)
    res["_tools"] = {r["n"]: r["tool"] for r in rows}
    real = run_real(rows, args, w, copy_dir)
    problems = compare_runs(res, seen, real, w, copy_dir, original)
    preview_ok = not res["mismatch"]
    EDGE[name] = {"rehearsal_vs_real": "match" if not problems else problems,
                  "preview_vs_rehearsal": "match" if preview_ok else [s["why"] for s in res["steps"] if s.get("why")],
                  "status": res["status"],
                  "steps": [{"n": s["n"], "status": s["status"],
                             "result": os.path.basename(s["actual"]) if s.get("actual") else s.get("error", "")[:120]}
                            for s in res["steps"]]}
    _write_stat("edge_cases", EDGE)
    return res, problems


@pytest.mark.parametrize("case", ["case_only_rename", "long_names", "reserved_names", "trailing_dots_spaces",
                                  "read_only", "collision_chain", "empty_folders"])
def test_seeded_edge_cases(case, tmp_path, fake_bin):
    w = tmp_path / "w"
    w.mkdir()
    (w / "Docs").mkdir()
    if case == "case_only_rename":
        (w / "report.txt").write_text("r", encoding="utf-8")
        (w / "Notes").mkdir()
        steps = [("rename_file", {"path": str(w / "report.txt"), "new_name": "Report.txt"}),
                 ("rename_file", {"path": str(w / "Notes"), "new_name": "NOTES"}),
                 ("move_file", {"source": str(w / "Docs"), "destination": str(w / "notes")})]
    elif case == "long_names":
        deep = w
        for i in range(6):
            deep = deep / ("long-folder-name-" + "x" * 30 + str(i))
        deep.mkdir(parents=True)
        (deep / ("file-" + "y" * 60 + ".txt")).write_text("long", encoding="utf-8")
        assert len(str(deep / ("file-" + "y" * 60 + ".txt"))) > 260
        steps = [("rename_file", {"path": str(deep / ("file-" + "y" * 60 + ".txt")), "new_name": "z" * 80 + ".txt"}),
                 ("create_folder", {"path": str(deep / ("sub-" + "q" * 50))}),
                 ("move_file", {"source": str(deep / ("z" * 80 + ".txt")), "destination": str(deep / ("sub-" + "q" * 50))}),
                 ("copy_file", {"source": str(deep / ("sub-" + "q" * 50)), "destination": str(w / "Docs")})]
    elif case == "reserved_names":
        (w / "a.txt").write_text("a", encoding="utf-8")
        steps = [("create_file", {"path": str(w / "Docs" / "CON.txt"), "text": "x"}),
                 ("rename_file", {"path": str(w / "a.txt"), "new_name": "NUL"}),
                 ("create_folder", {"path": str(w / "AUX")}),
                 ("create_file", {"path": str(w / "Docs" / "COM1"), "text": "x"})]
    elif case == "trailing_dots_spaces":
        (w / "a.txt").write_text("a", encoding="utf-8")
        (w / "b.txt").write_text("b", encoding="utf-8")
        steps = [("rename_file", {"path": str(w / "a.txt"), "new_name": "final."}),
                 ("rename_file", {"path": str(w / "b.txt"), "new_name": "draft  "}),
                 ("create_folder", {"path": str(w / "Folder.")}),
                 ("create_file", {"path": str(w / "Docs" / "x.txt "), "text": "x"})]
    elif case == "read_only":
        for n in ("ro.txt", "ro2.txt", "ro3.txt"):
            (w / n).write_text(n, encoding="utf-8")
            set_attr(w / n, rehearsal.FILE_ATTRIBUTE_READONLY)
        set_attr(w / "Docs", rehearsal.FILE_ATTRIBUTE_READONLY)
        steps = [("move_file", {"source": str(w / "ro.txt"), "destination": str(w / "Docs")}),
                 ("rename_file", {"path": str(w / "ro2.txt"), "new_name": "ro-renamed.txt"}),
                 ("copy_file", {"source": str(w / "Docs" / "ro.txt"), "destination": str(w)}),
                 ("recycle_file", {"path": str(w / "ro3.txt")}),
                 ("create_file", {"path": str(w / "Docs" / "new.txt"), "text": "in a read-only folder"})]
    elif case == "collision_chain":
        for n in ("a.txt", "a (2).txt", "a (3).txt", "Docs/a.txt", "Docs/a (2).txt"):
            (w / n).write_text(n, encoding="utf-8")
        (w / "x").mkdir()
        (w / "x" / "a.txt").write_text("x/a", encoding="utf-8")
        steps = [("move_file", {"source": str(w / "a.txt"), "destination": str(w / "Docs")}),
                 ("move_file", {"source": str(w / "x" / "a.txt"), "destination": str(w / "Docs")}),
                 ("create_file", {"path": str(w / "a.txt"), "text": "again"}),
                 ("copy_file", {"source": str(w / "a (2).txt"), "destination": str(w / "Docs" / "a.txt")}),
                 ("create_folder", {"path": str(w / "Docs" / "a.txt")})]
    else:  # empty_folders
        (w / "E1").mkdir()
        (w / "E1" / "E2").mkdir()
        (w / "E3").mkdir()
        steps = [("move_file", {"source": str(w / "E1"), "destination": str(w / "Docs")}),
                 ("rename_file", {"path": str(w / "E3"), "new_name": "E3b"}),
                 ("copy_file", {"source": str(w / "Docs" / "E1"), "destination": str(w)}),
                 ("recycle_file", {"path": str(w / "E3b")})]
    res, problems = _edge(case, w, steps, tmp_path / "copy", fake_bin)
    assert problems == [], (case, problems, res["steps"])
    clear_attrs(str(tmp_path))


def test_seeded_cross_volume_move(tmp_path, fake_bin):
    import string
    other = None
    sysdrive = os.path.splitdrive(str(tmp_path))[0].upper()
    for letter in string.ascii_uppercase[2:]:
        root = f"{letter}:\\"
        if f"{letter}:" != sysdrive and os.path.isdir(root) and \
                ctypes.windll.kernel32.GetDriveTypeW(root) == file_ops.DRIVE_FIXED:
            other = root
            break
    if other is None:
        EDGE["cross_volume_move"] = {"rehearsal_vs_real": "skipped: no second fixed drive"}
        _write_stat("edge_cases", EDGE)
        pytest.skip("no second fixed drive on this machine")
    import tempfile
    target = tempfile.mkdtemp(prefix="ark-b3-xvol-", dir=other)
    try:
        w = tmp_path / "w"
        w.mkdir()
        (w / "report.pdf").write_bytes(os.urandom(200 * 1024))
        (w / "pics").mkdir()
        (w / "pics" / "p1.jpg").write_bytes(os.urandom(50 * 1024))
        t = os.path.join(target, "dest")
        os.mkdir(t)
        steps = [("move_file", {"source": str(w / "report.pdf"), "destination": t}),
                 ("move_file", {"source": str(w / "pics"), "destination": t})]
        rows, args = rows_for(steps)
        assert all(r["change"].get("cross_volume") for r in rows)
        res = rehearsal.rehearse(rows, args, "t-xvol", mode="automatic")
        assert res["status"] == "done" and res["mismatch"] == [], res
        assert res["copied_bytes"] == 250 * 1024                    # bytes needed for the hash check: real copies
        assert os.listdir(t) == [] and (w / "report.pdf").exists()  # nothing happened for real
        real = run_real(rows, args, w, w)                           # now for real (fake bin for the originals)
        assert [v[0] for v in real.values()] == ["ok", "ok"]
        got = {s["n"]: s["actual"] for s in res["steps"]}
        assert {n: os.path.normcase(p) for n, (_, p) in real.items()} == {n: os.path.normcase(p) for n, p in got.items()}
        EDGE["cross_volume_move"] = {"rehearsal_vs_real": "match", "preview_vs_rehearsal": "match",
                                     "status": res["status"], "second_drive": other[0]}
        _write_stat("edge_cases", EDGE)
    finally:
        clear_attrs(target)
        shutil.rmtree(target, ignore_errors=True)


def test_block_clone_is_tried_on_refs_and_falls_back_to_a_copy(work, monkeypatch):
    calls = []
    monkeypatch.setattr(rehearsal, "_volume", lambda p: (calls.append(p) or (42, "ReFS")))
    rows, args = rows_for([("copy_file", {"source": str(work / "b.txt"), "destination": str(work / "Docs")})])
    seen, hook = capture(work)
    res = rehearsal.rehearse(rows, args, "t-clone", mode="always", on_shadow=hook)
    assert calls and res["status"] == "done" and res["mismatch"] == []
    assert res["copies"] == 1 and res["clones"] == 0          # NTFS can't clone: the copy is made instead
    assert seen["tree"]["b.txt"][2] == sha(work / "b.txt")


# ═══ the match-rate property test ═══════════════════════════════════════
def _write_stat(key, value):
    path = os.environ.get("ARK_REHEARSAL_STATS_FILE")
    if not path:
        return
    try:
        data = json.loads(open(path, encoding="utf-8").read())
    except (OSError, ValueError):
        data = {}
    data[key] = value
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, default=str)


def match_rate_run(n_plans, seed):
    """n_plans random file plans (5-30 steps, the R3 generator). Each is
    rehearsed on a shadow of the world's folder, then run for real on an
    identical copy; per-step results and the trees are compared."""
    from tests.rewind_harness import ACTIONS, _literal_step, world
    rnd = random.Random(seed)
    stats = {"plans": 0, "steps": 0, "match": 0, "by_tool": {}, "plan_trees_match": 0, "mismatches": [],
             "preview_disagreed": 0, "elapsed_s": 0.0}
    t0 = time.monotonic()
    for k in range(n_plans):
        ops = [(rnd.choice(ACTIONS), rnd.randint(0, 50), rnd.randint(0, 50)) for _ in range(rnd.randint(5, 30))]
        with world() as w:
            root = w["root"]
            overlay = preview.World()
            steps = []
            for i, op in enumerate(ops):
                st = _literal_step(overlay, root, op, i)
                if st is None:
                    continue
                try:
                    preview.dry_run(st[0], st[1], overlay)
                except Exception:
                    pass
                steps.append(st)
            rows, args = rows_for(steps)
            original = tree(root)
            copy_dir = os.path.join(w["tmp"], "copy")
            shutil.copytree(root, copy_dir)
            seen, hook = capture(root)
            res = rehearsal.rehearse(rows, args, f"t-prop-{k}", mode="always", on_shadow=hook)
            res["_tools"] = {r["n"]: r["tool"] for r in rows}
            real = run_real(rows, args, root, copy_dir)
            problems = compare_runs(res, seen, real, root, copy_dir, original)
            stats["plans"] += 1
            stats["preview_disagreed"] += bool(res["mismatch"])
            stats["plan_trees_match"] += not any(p.startswith("tree:") for p in problems)
            bad_steps = {int(p.split(":")[0].split()[1]) for p in problems if p.startswith("step ")}
            for r in rows:
                if r["tool"] not in file_ops.REHEARSAL_HANDLERS or r["decision"] == "refused":
                    continue
                if r["n"] not in real and not any(s["n"] == r["n"] and s.get("status") in ("match", "mismatch")
                                                  for s in res["steps"]):
                    continue                     # not reached in either run
                t = stats["by_tool"].setdefault(r["tool"], [0, 0])
                t[0] += 1
                stats["steps"] += 1
                if r["n"] not in bad_steps:
                    t[1] += 1
                    stats["match"] += 1
            if problems:
                stats["mismatches"].append({"plan": k, "ops": ops, "problems": problems[:10]})
    stats["elapsed_s"] = round(time.monotonic() - t0, 1)
    stats["rate"] = round(stats["match"] / stats["steps"], 4) if stats["steps"] else None
    stats["by_tool_rate"] = {t: round(v[1] / v[0], 4) for t, v in stats["by_tool"].items()}
    return stats


DEFAULT_PLANS = int(os.getenv("ARK_REHEARSAL_PLANS", "60"))


@pytest.mark.timeout(1800)
def test_rehearsal_matches_a_real_run_on_random_plans():
    stats = match_rate_run(DEFAULT_PLANS, 20261227)
    _write_stat(f"match_rate_{DEFAULT_PLANS}", stats)
    assert stats["mismatches"] == [], json.dumps(stats["mismatches"][:3], default=str)[:4000]
    assert stats["rate"] == 1.0 and stats["plans"] == DEFAULT_PLANS


@pytest.mark.slow
@pytest.mark.timeout(7200)
def test_rehearsal_matches_a_real_run_on_500_random_plans():
    stats = match_rate_run(500, 500500)
    _write_stat("match_rate_500", stats)
    assert stats["mismatches"] == [], json.dumps(stats["mismatches"][:3], default=str)[:4000]
    assert stats["rate"] == 1.0
