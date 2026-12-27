"""Branch B2: blast radius (docs/proposal_branch.md, section 2 and the B2 row
of section 7). Fakes only in the sense of the machine: every detector runs
for real against seeded worlds in temp folders (real .lnk files, real git
repos, real helper processes holding files open). No model calls."""
import ast
import json
import os
import shutil
import struct
import subprocess
import sys
import time

import pytest

from app import blast_radius, card_view, lnk_scan
from app.approval_manager import ApprovalChannelError
from tests.test_preview_r3 import cleanup_plan, plan_task, pstack  # noqa: F401  (fixture)
from tests.test_file_ops_s3 import FakeBin, fake_bin  # noqa: F401  (fixture)
from tests.test_system_control_s2 import FakeDesk, desk  # noqa: F401  (fixture)
from tests.test_ledger_r1 import step  # noqa: F401
from tests.test_rewind_r2 import stack  # noqa: F401  (fixture)

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CASES = os.path.join(REPO, "tests", "data", "blast_radius_cases", "cases.json")
WINDOWS = sys.platform == "win32"
GIT = shutil.which("git")


# ═══ a writer for real .lnk files ([MS-SHLLINK]) ══════════════════════════
def _ansi(s):
    return s.encode("mbcs" if WINDOWS else "latin-1", "replace") + b"\0"


def write_lnk(path, target, form="local", rel_base=None):
    """A shell link in the documented format: local (LinkInfo with a local
    base path), unc (CommonNetworkRelativeLink), relative (RELATIVE_PATH
    only), env (EnvironmentVariableDataBlock) or corrupt."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if form == "corrupt":
        with open(path, "wb") as f:
            f.write(b"\x4c\x00\x00\x00not a shell link at all")
        return
    flags = 0x80                                     # IsUnicode
    body = b""
    if form in ("local", "unc"):
        flags |= 0x02
        if form == "local":
            base_a, base_u = _ansi(target), target.encode("utf-16-le") + b"\0\0"
            vol = struct.pack("<4I", 0x11, 3, 0x1234, 0x10) + b"\0"
            hdr = 0x24
            off_vol = hdr
            off_base = off_vol + len(vol)
            off_suffix = off_base + len(base_a)
            off_base_u = off_suffix + 1
            off_suffix_u = off_base_u + len(base_u)
            tail = vol + base_a + b"\0" + base_u + b"\0\0"
            size = hdr + len(tail)
            info = struct.pack("<9I", size, hdr, 0x01, off_vol, off_base, 0, off_suffix, off_base_u, off_suffix_u) + tail
        else:
            share, _, suffix = target[2:].partition("\\")
            server, _, rest = suffix.partition("\\")
            net_name = "\\\\" + share + "\\" + server
            cnrl_name = _ansi(net_name)
            cnrl = struct.pack("<5I", 0x14 + len(cnrl_name), 0, 0x14, 0, 0) + cnrl_name
            hdr = 0x1C
            off_cnrl = hdr
            off_suffix = off_cnrl + len(cnrl)
            tail = cnrl + _ansi(rest)
            size = hdr + len(tail)
            info = struct.pack("<7I", size, hdr, 0x02, 0, 0, off_cnrl, off_suffix) + tail
        body += info
    strings = b""
    if form == "relative":
        flags |= 0x08
        rel = os.path.relpath(target, rel_base or os.path.dirname(path))
        strings += struct.pack("<H", len(rel)) + rel.encode("utf-16-le")
    extra = b""
    if form == "env":
        flags |= 0x200
        ansi = _ansi(target)[:260].ljust(260, b"\0")
        wide = (target.encode("utf-16-le") + b"\0\0")[:520].ljust(520, b"\0")
        extra = struct.pack("<2I", 8 + 260 + 520, 0xA0000001) + ansi + wide
    extra += b"\0\0\0\0"
    header = struct.pack("<I", 0x4C) + lnk_scan.LINK_CLSID + struct.pack("<2I", flags, 0) + b"\0" * 24 \
        + struct.pack("<3I", 0, 0, 1) + b"\0" * 12
    with open(path, "wb") as f:
        f.write(header + body + strings + extra)


def windows_links(specs):
    """Real shortcuts made by Windows itself (WScript.Shell), in one call."""
    lines = ["$sh = New-Object -ComObject WScript.Shell"]
    for at, target in specs:
        os.makedirs(os.path.dirname(at), exist_ok=True)
        lines.append(f"$s = $sh.CreateShortcut('{at}'); $s.TargetPath = '{target}'; $s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", "; ".join(lines)],
                   check=True, capture_output=True, timeout=120)


def test_lnk_parser_reads_every_form(tmp_path):
    t = str(tmp_path / "work" / "budget.xlsx")
    for form in ("local", "relative", "env"):
        p = str(tmp_path / f"{form}.lnk")
        write_lnk(p, t if form != "env" else "%ARKB2T%\\work\\budget.xlsx", form)
        os.environ["ARKB2T"] = str(tmp_path)
        got = lnk_scan.read(p)
        assert os.path.normcase(got["target"]) == os.path.normcase(t), (form, got)
    p = str(tmp_path / "unc.lnk")
    write_lnk(p, "\\\\fileserver\\team\\docs\\plan.docx", "unc")
    assert lnk_scan.read(p)["target"] == "\\\\fileserver\\team\\docs\\plan.docx"
    write_lnk(str(tmp_path / "bad.lnk"), t, "corrupt")
    with pytest.raises(lnk_scan.LnkError):
        lnk_scan.read(str(tmp_path / "bad.lnk"))
    res = lnk_scan.scan([(str(tmp_path), False)])
    assert res["scanned"] == 5 and res["unreadable"] == 1 and res["complete"]


@pytest.mark.skipif(not WINDOWS, reason="WScript.Shell is Windows only")
def test_lnk_parser_agrees_with_windows_own_shortcuts(tmp_path):
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "a.txt").write_text("a")
    specs = [(str(tmp_path / "s" / "a.lnk"), str(tmp_path / "x" / "a.txt")),
             (str(tmp_path / "s" / "missing.lnk"), str(tmp_path / "x" / "not-there.txt")),
             (str(tmp_path / "s" / "folder.lnk"), str(tmp_path / "x"))]
    windows_links(specs)
    for at, target in specs:
        assert os.path.normcase(lnk_scan.read(at)["target"]) == os.path.normcase(target)


def test_shortcut_scan_stops_at_the_cap(tmp_path):
    for i in range(30):
        write_lnk(str(tmp_path / "d" / f"{i}.lnk"), str(tmp_path / "t.txt"))
    res = lnk_scan.scan([(str(tmp_path / "d"), True)], cap=12)
    assert res["scanned"] == 12 and not res["complete"]
    assert lnk_scan.MAX_LINKS == 2000


# ═══ the seeded corpus ══════════════════════════════════════════════════
HELPER = r'''
import sys, ctypes
from ctypes import wintypes
k = ctypes.WinDLL("kernel32", use_last_error=True)
k.CreateFileW.restype = wintypes.HANDLE
k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                          wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
hs = []
for spec in sys.argv[1:]:
    share = 7 if spec.startswith("D:") else 3          # read|write (+ delete for "D:")
    h = k.CreateFileW(spec[2:], 0x80000000, share, None, 3, 0x80, None)
    if h in (None, wintypes.HANDLE(-1).value):
        sys.exit("open failed: " + spec)
    hs.append(h)
print("ready", flush=True)
sys.stdin.read()
'''


def start_holder(specs):
    p = subprocess.Popen([sys.executable, "-c", HELPER, *specs], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
    line = p.stdout.readline()
    assert line.strip() == "ready", p.stderr.read()
    return p


def stop_holder(p):
    """Our own helper: closing its stdin lets it exit by itself."""
    try:
        p.stdin.close()
        p.wait(timeout=10)
    except Exception:
        p.terminate()
        p.wait(timeout=10)


def _git(cwd, *args):
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
    subprocess.run([GIT, "-c", "user.name=ARK test", "-c", "user.email=test@example.invalid",
                    "-c", "commit.gpgsign=false", "-c", "init.defaultBranch=main", "-c", "protocol.file.allow=always",
                    *args], cwd=cwd, env=env, check=True, capture_output=True, timeout=60)


def build_git_world(root):
    def w(rel, text="x"):
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
    src = os.path.join(root, "extsrc")
    w("extsrc/ext.c", "int ext;")
    _git(src, "init", "-q")
    _git(src, "add", "-A")
    _git(src, "commit", "-q", "-m", "ext")
    site = os.path.join(root, "site")
    for rel in ("a.txt", "docs/guide.md", "docs/img/logo.png", "space name.txt", "\u00fcn\u00efcode.txt"):
        w("site/" + rel)
    w("site/.gitignore", "*.log\nbuild/\n")
    _git(site, "init", "-q")
    _git(site, "add", "-A")
    _git(site, "commit", "-q", "-m", "site")
    w("site/staged.txt")
    _git(site, "add", "staged.txt")
    for rel in ("new.txt", "docs/draft.md", "debug.log", "build/out.bin"):
        w("site/" + rel)
    w("site/vendor/lib/lib.c")
    lib = os.path.join(site, "vendor", "lib")
    _git(lib, "init", "-q")
    _git(lib, "add", "lib.c")
    _git(lib, "commit", "-q", "-m", "lib")
    w("site/vendor/lib/tmp.c")
    _git(site, "submodule", "add", "-q", src.replace("\\", "/"), "ext")
    w("site/ext/scratch.txt")
    w("loose/notes.txt")
    w("site/old/.keep")


HELD = {"a.txt": "N1", "b.txt": "D1", "dir/c.txt": "N1", "two.txt": "N1", "d.docx": "D2"}


def build_held_world(root):
    names = list(HELD) + ["free.txt", "closed.txt"] + [f"many/f{i:02}.txt" for i in range(70)]
    for rel in names:
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write("held world")
    os.makedirs(os.path.join(root, "out"), exist_ok=True)
    with open(os.path.join(root, "closed.txt"), "rb"):
        pass                                           # opened and closed again before the scan
    one = [f"{m[0]}:{os.path.join(root, r)}" for r, m in HELD.items() if m.endswith("1")]
    two = [f"{m[0]}:{os.path.join(root, r)}" for r, m in HELD.items() if m.endswith("2")]
    two += [f"N:{os.path.join(root, 'two.txt')}", f"N:{os.path.join(root, 'many', 'f42.txt')}"]
    return [start_holder(one), start_holder(two)]


def _resolve(p, case_dir, worlds):
    if p.startswith("@held/"):
        return os.path.normpath(os.path.join(worlds["held"], p[6:]))
    if p.startswith("@git/"):
        return os.path.normpath(os.path.join(worlds["git"], p[5:]))
    if p.startswith("@sys/"):
        return os.path.normpath(os.path.expanduser(p[5:]))
    if p.startswith("\\\\"):
        return p
    return os.path.normpath(os.path.join(case_dir, p))


def _items(path):
    if os.path.isdir(path):
        out = [["", "dir", None]]
        for base, dirs, files in os.walk(path):
            for d in dirs:
                out.append([os.path.relpath(os.path.join(base, d), path), "dir", None])
            for f in files:
                full = os.path.join(base, f)
                out.append([os.path.relpath(full, path), "file", os.path.getsize(full)])
        return out
    return [["", "file", os.path.getsize(path) if os.path.exists(path) else None]]


def rows_for(case, case_dir, worlds):
    rows, args = [], {}
    for n, op in enumerate(case["plan"], 1):
        kind = op["op"]
        r = lambda key: _resolve(op[key], case_dir, worlds)
        if kind in ("move", "rename"):
            change = {"kind": "move", "source": r("src"), "path": r("dst"), "items": _items(r("src")),
                      "cross_volume": False, "source_kept": False}
            tool, a = ("rename_file" if kind == "rename" else "move_file"), {"source": r("src"), "destination": r("dst")}
        elif kind == "recycle":
            change = {"kind": "recycle", "path": r("path"), "items": _items(r("path")),
                      "eligible": op.get("eligible", True), "reason": op.get("reason")}
            tool, a = "recycle_file", {"path": r("path")}
        elif kind == "copy":
            change = {"kind": "copy", "source": r("src"), "path": r("dst"), "items": _items(r("src"))}
            tool, a = "copy_file", {"source": r("src"), "destination": r("dst")}
        elif kind == "create_file":
            change, tool, a = {"kind": "file_create", "path": r("path"), "size": op.get("size", 0)}, "create_file", {"path": r("path")}
        elif kind == "create_dir":
            change, tool, a = {"kind": "dir_create", "path": r("path")}, "create_folder", {"path": r("path")}
        elif kind == "close":
            change = {"kind": "close", "program": op["program"], "window_id": 1, "irreversible": True}
            tool, a = "close_window", {"process_image": op["program"]}
        elif kind == "window":
            change, tool, a = {"kind": "window", "program": op["program"], "window_id": 1}, "move_window", {}
        else:
            change, tool, a = {"kind": "unpreviewable"}, op.get("tool", "other"), {}
        decision = "asks"
        if op.get("refused"):
            decision, change = "refused", {"kind": "problem", "problem": "refused"}
        rows.append({"n": n, "tool": tool, "summary": f"{kind} {os.path.basename(str(a.get('source') or a.get('path') or op.get('program') or ''))}",
                     "decision": decision, "change": change})
        args[n] = a
    return rows, args


def _build_case(case, case_dir, worlds, winshell):
    for rel, size in (case.get("files") or {}).items():
        p = _resolve(rel, case_dir, worlds)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(b"\0" * size)
    for link in case.get("links") or []:
        at = _resolve(link["at"], case_dir, worlds)
        target = _resolve(link["target"], case_dir, worlds) if not link["target"].startswith("\\\\") else link["target"]
        if link["form"] == "winshell":
            winshell.append((at, target))
        elif link["form"] == "env":
            write_lnk(at, "%ARKB2CASE_" + case["id"].replace("-", "_").upper() + "%\\"
                      + os.path.relpath(target, case_dir), "env")
            os.environ["ARKB2CASE_" + case["id"].replace("-", "_").upper()] = case_dir
        else:
            write_lnk(at, target, link["form"])


def _detail_ok(case, sig):
    det = case["detector"]
    want_steps = case.get("expect_steps")
    if det == "shortcuts":
        got_steps = sorted({i["step"] for i in sig.get("items") or []})
        if case.get("expect_count") and sig["findings"] != case["expect_count"]:
            return f"{sig['findings']} shortcuts, expected {case['expect_count']}"
    elif det == "open_files":
        got_steps = sorted({i["step"] for i in sig.get("items") or []})
        if case.get("expect_count") and sig["findings"] != case["expect_count"]:
            return f"{sig['findings']} open files, expected {case['expect_count']}"
        if case.get("expect_apps") and max([i.get("holders", 0) for i in sig.get("items") or []] or [0]) != case["expect_apps"]:
            return f"holders {[i.get('holders') for i in sig.get('items') or []]}, expected {case['expect_apps']}"
    elif det == "git":
        got = {k: sum(r[k] for r in sig.get("repos") or []) for k in ("tracked", "untracked", "ignored")}
        if got != case["expect_git"]:
            return f"git counts {got}, expected {case['expect_git']}"
        got_steps = sorted({n for r in sig.get("repos") or [] for n in r.get("tracked_steps") or []})
    elif det == "irreversible":
        got_steps = sig.get("steps") or []
    else:
        got_kinds = sorted({i["kind"] for i in sig.get("items") or []})
        if case.get("expect_kinds") and got_kinds != sorted(case["expect_kinds"]):
            return f"kinds {got_kinds}, expected {sorted(case['expect_kinds'])}"
        got_steps = sorted({i["step"] for i in sig.get("items") or []})
    if want_steps and got_steps != want_steps:
        return f"steps {got_steps}, expected {want_steps}"
    return None


def run_corpus(tmp, monkeypatch):
    data = json.load(open(CASES, encoding="utf-8"))["cases"]
    worlds, holders, skipped = {}, [], {}
    try:
        if GIT:
            worlds["git"] = os.path.join(tmp, "_git")
            build_git_world(worlds["git"])
        if WINDOWS:
            worlds["held"] = os.path.join(tmp, "_held")
            holders = build_held_world(worlds["held"])
        prepared, winshell = [], []
        for case in data:
            if case["detector"] == "git" and not GIT:
                skipped[case["id"]] = "git isn't installed"
                continue
            if case["detector"] == "open_files" and not WINDOWS:
                skipped[case["id"]] = "Restart Manager is Windows only"
                continue
            if any(l["form"] == "winshell" for l in case.get("links") or []) and not WINDOWS:
                skipped[case["id"]] = "WScript.Shell is Windows only"
                continue
            case_dir = os.path.join(tmp, case["id"])
            os.makedirs(case_dir, exist_ok=True)
            _build_case(case, case_dir, worlds, winshell)
            prepared.append((case, case_dir))
        if winshell:
            windows_links(winshell)
        if WINDOWS:
            from app import win_restart_manager
            monkeypatch.setattr(blast_radius, "open_files_provider", win_restart_manager.open_by)
        results = []
        for case, case_dir in prepared:
            monkeypatch.setattr(blast_radius, "shortcut_roots", lambda d=case_dir: [
                (os.path.join(d, "desktop"), True), (os.path.join(d, "publicdesktop"), True),
                (os.path.join(d, "startmenu"), True), (os.path.join(d, "quicklaunch"), True),
                (os.path.join(d, "recent"), False)])
            monkeypatch.setattr(blast_radius, "cloud_roots", lambda d=case_dir: [
                (os.path.join(d, "OneDrive"), "OneDrive"), (os.path.join(d, "Dropbox"), "Dropbox")])
            monkeypatch.setattr(blast_radius, "profile_roots", lambda d=case_dir: [os.path.join(d, "home")] + [
                os.path.join(d, "home", f) for f in blast_radius.PROFILE_FOLDERS])
            monkeypatch.setattr(blast_radius, "bin_quota", lambda root, q=case.get("quota"): q)
            rows, args = rows_for(case, case_dir, worlds)
            t0 = time.perf_counter()
            out = blast_radius.analyse(rows, step_args=args)
            sig = out["signals"][case["detector"]]
            found = sig["status"] != "not_checked" and sig["findings"] > 0
            why = None
            if sig["status"] == "not_checked":
                why = f"not checked: {sig.get('reason')}"
            elif found != case["expect"]:
                why = f"reported {sig['findings']} finding(s), expected {'some' if case['expect'] else 'none'}"
            else:
                why = _detail_ok(case, sig) if found or case["detector"] == "git" else None
            results.append({"id": case["id"], "detector": case["detector"], "expect": case["expect"],
                            "correct": why is None, "why": why, "ms": round((time.perf_counter() - t0) * 1000, 1)})
            if why is not None:                     # a miss: show what the detector really said
                print("  MISS DETAIL", case["id"], json.dumps(sig, default=str)[:1500],
                      "| rows:", json.dumps(rows, default=str)[:1500])
                if os.getenv("ARK_B2_MISS_LOG"):         # A1 repro runs collect every miss
                    with open(os.getenv("ARK_B2_MISS_LOG"), "a", encoding="utf-8") as f:
                        f.write(json.dumps({"case": case["id"], "why": why, "sig": sig, "rows": rows,
                                            "git_state": _git_miss_state(rows) if case["detector"] == "git" else None},
                                           default=str) + "\n")
        return results, skipped
    finally:
        for h in holders:
            stop_holder(h)


def _git_miss_state(rows):
    """A1 repro: right after a git miss, what the moved repo's .git looks like
    and what git says now (traced), plus GIT_*/HOME in this test process."""
    out = {"env": {k: v for k, v in os.environ.items() if k.startswith("GIT_") or k in ("HOME", "XDG_CONFIG_HOME")},
           "mismatch": list(blast_radius.LAST_GIT_MISMATCH)}
    try:
        src = rows[0]["change"]["source"]
        dot = os.path.join(src, ".git")
        out["dot_git"] = sorted(os.listdir(dot)) if os.path.isdir(dot) else ("file" if os.path.exists(dot) else None)
        for name in ("HEAD", "objects", "refs", "index", "commondir", "config"):
            q = os.path.join(dot, name)
            out[name] = ("dir" if os.path.isdir(q) else open(q, "rb").read()[:60].decode("utf-8", "replace")
                         if name == "HEAD" and os.path.isfile(q) else os.path.isfile(q))
        env = dict(blast_radius._git_env(), GIT_TRACE_SETUP="1")
        r = subprocess.run([GIT, "rev-parse", "--show-toplevel", "--git-dir"], cwd=src, env=env,
                           capture_output=True, timeout=10)
        out["rerun"] = {"rc": r.returncode, "out": r.stdout.decode("utf-8", "replace")[-400:],
                        "trace": r.stderr.decode("utf-8", "replace")[-1500:]}
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def metrics(results):
    out = {}
    for det in blast_radius.FINDING_SIGNALS:
        rs = [r for r in results if r["detector"] == det]
        tp = sum(1 for r in rs if r["expect"] and r["correct"])
        fn = sum(1 for r in rs if r["expect"] and not r["correct"])
        tn = sum(1 for r in rs if not r["expect"] and r["correct"])
        fp = sum(1 for r in rs if not r["expect"] and not r["correct"])
        out[det] = {"cases": len(rs), "tp": tp, "fp": fp, "fn": fn, "tn": tn,
                    "precision": round(tp / (tp + fp), 3) if tp + fp else None,
                    "recall": round(tp / (tp + fn), 3) if tp + fn else None,
                    "misses": [f"{r['id']}: {r['why']}" for r in rs if not r["correct"]]}
    return out


# A1: ARK_B2_CORPUS_REPEAT=N runs the corpus N times (pytest-randomly
# scatters the copies through the suite), to measure flakiness in
# full-suite conditions.
@pytest.mark.parametrize("rep", range(max(1, int(os.getenv("ARK_B2_CORPUS_REPEAT", "1") or 1))))
def test_seeded_corpus_precision_and_recall(tmp_path, monkeypatch, rep):
    data = json.load(open(CASES, encoding="utf-8"))["cases"]
    assert len(data) == 120
    assert {d: sum(1 for c in data if c["detector"] == d) for d in blast_radius.FINDING_SIGNALS} == {
        "irreversible": 20, "shortcuts": 30, "open_files": 20, "git": 25, "sensitive": 25}
    results, skipped = run_corpus(str(tmp_path), monkeypatch)
    m = metrics(results)
    report = {"metrics": m, "skipped": skipped, "cases_run": len(results)}
    print("B2 corpus:", json.dumps({d: {k: v for k, v in x.items() if k != "misses"} for d, x in m.items()}))
    for d, x in m.items():
        for miss in x["misses"]:
            print("  MISS", d, miss)
    if os.getenv("ARK_B2_EVAL_OUT"):
        with open(os.getenv("ARK_B2_EVAL_OUT"), "w", encoding="utf-8") as f:
            json.dump(dict(report, results=results), f, indent=1, ensure_ascii=False)
    # targets: recall 100% for irreversible, protected and sensitive; >= 95% for shortcuts and open files
    assert m["irreversible"]["recall"] == 1.0, m["irreversible"]["misses"]
    assert m["sensitive"]["recall"] == 1.0, m["sensitive"]["misses"]
    if m["shortcuts"]["cases"]:
        assert m["shortcuts"]["recall"] >= 0.95, m["shortcuts"]["misses"]
    if m["open_files"]["cases"]:
        assert m["open_files"]["recall"] >= 0.95, m["open_files"]["misses"]
    if m["git"]["cases"]:
        assert m["git"]["recall"] >= 0.95, m["git"]["misses"]
    for d, x in m.items():
        assert x["precision"] is None or x["precision"] >= 0.9, (d, x["misses"])


# ═══ budgets: "not checked", never zero ═════════════════════════════════
MOVE_ROWS = [{"n": 1, "tool": "move_file", "summary": "move a.txt", "decision": "asks",
              "change": {"kind": "move", "source": "C:\\w\\a.txt", "path": "C:\\w\\b\\a.txt", "items": [["", "file", 3]]}}]


def test_every_detector_that_runs_out_of_time_shows_not_checked(monkeypatch):
    slow = {name: (lambda rows, deadline: time.sleep(0.6) or {"findings": 0, "lines": []})
            for name in blast_radius.SIGNALS}
    monkeypatch.setattr(blast_radius, "DETECTORS", slow)
    t0 = time.monotonic()
    out = blast_radius.analyse(MOVE_ROWS, budgets={n: 0.05 for n in blast_radius.SIGNALS})
    assert time.monotonic() - t0 < 0.5
    for name in blast_radius.SIGNALS:
        s = out["signals"][name]
        assert s["status"] == "not_checked" and "timed out" in s["reason"] and s["lines"] == []
    # fail closed (B2 fixes): nothing could be checked, so the card is click-only
    assert out["not_checked"] == list(blast_radius.SIGNALS) and out["click_only"]
    v = blast_radius.view(out)
    assert v["clean"] == "" and v["size"] is None                         # nothing shown as clean or zero
    assert [x.split(":")[0] for x in v["not_checked"]] == ["Size", "Undo", "Shortcuts", "Open files", "Git",
                                                             "Sensitive folders"]
    assert all("not checked" in x for x in v["not_checked"])


def test_the_hard_cap_bounds_the_whole_analysis(monkeypatch):
    slow = {name: (lambda rows, deadline: time.sleep(2) or {}) for name in blast_radius.SIGNALS}
    monkeypatch.setattr(blast_radius, "DETECTORS", slow)
    t0 = time.monotonic()
    out = blast_radius.analyse(MOVE_ROWS, hard_cap=0.3)
    assert time.monotonic() - t0 < 1.0 and out["not_checked"] == list(blast_radius.SIGNALS)


def test_a_detector_that_fails_or_times_out_inside_shows_not_checked(monkeypatch):
    def boom(rows, deadline):
        raise OSError("access denied")

    def late(rows, deadline):
        raise TimeoutError("Restart Manager ran out of time")
    monkeypatch.setattr(blast_radius, "DETECTORS", dict(blast_radius.DETECTORS, git=boom, open_files=late))
    monkeypatch.setattr(blast_radius, "open_files_provider", lambda p, d: (_ for _ in ()).throw(TimeoutError("x")))
    out = blast_radius.analyse(MOVE_ROWS)
    assert out["signals"]["git"] == {"status": "not_checked", "lines": [], "findings": 0,
                                     "reason": "OSError: access denied"}
    assert out["signals"]["open_files"]["status"] == "not_checked"
    assert "timed out" in out["signals"]["open_files"]["reason"]
    v = blast_radius.view(out)
    assert "Git: not checked (OSError: access denied), so this needs a click." in v["not_checked"]
    assert "git-tracked" not in v["clean"] and "open in another app" not in v["clean"]


def test_restart_manager_off_windows_is_not_checked(monkeypatch):
    from app import win_restart_manager as rm
    monkeypatch.setattr(rm, "_api", None)
    monkeypatch.setattr(rm.sys, "platform", "linux")
    with pytest.raises(rm.Unavailable):
        rm.open_by(["C:\\w\\a.txt"])
    monkeypatch.setattr(blast_radius, "open_files_provider", rm.open_by)
    out = blast_radius.analyse(MOVE_ROWS)
    assert out["signals"]["open_files"]["status"] == "not_checked"
    assert "only on Windows" in out["signals"]["open_files"]["reason"]


def test_shortcut_scan_cut_short_says_partly_checked(tmp_path, monkeypatch):
    monkeypatch.setattr(lnk_scan, "MAX_LINKS", 5)
    for i in range(8):
        write_lnk(str(tmp_path / "desk" / f"{i}.lnk"), str(tmp_path / "x.txt"))
    monkeypatch.setattr(blast_radius, "shortcut_roots", lambda: [(str(tmp_path / "desk"), True)])
    orig = lnk_scan.scan
    monkeypatch.setattr(lnk_scan, "scan", lambda roots, deadline=None, cap=None: orig(roots, deadline, 5))
    out = blast_radius.analyse(MOVE_ROWS)
    s = out["signals"]["shortcuts"]
    assert s["status"] == "partial" and "first 5 shortcuts" in s["reason"]
    assert "Shortcuts: partly checked (only the first 5 shortcuts were checked), so this needs a click." in blast_radius.view(out)["not_checked"]


# ═══ counts and the card text ═══════════════════════════════════════════
def test_counts_and_bytes_are_shown_but_are_not_findings():
    rows = [{"n": 1, "decision": "asks", "change": {"kind": "move", "source": "C:\\w\\d", "path": "C:\\w\\e\\d",
                                                    "items": [["", "dir", None], ["a", "file", 1024 * 1024],
                                                              ["b", "file", 512 * 1024], ["s", "dir", None]]}},
            {"n": 2, "decision": "asks", "change": {"kind": "file_create", "path": "C:\\w\\n.txt", "size": 100}},
            {"n": 3, "decision": "asks", "change": {"kind": "dir_create", "path": "C:\\w\\New"}},
            {"n": 4, "decision": "refused", "change": {"kind": "problem", "problem": "x"}}]
    c = blast_radius.detect_counts(rows, time.monotonic() + 1)
    assert (c["files"], c["folders"], c["bytes"]) == (3, 3, 1024 * 1024 + 512 * 1024 + 100)
    assert c["lines"] == ["3 files and 3 folders, 1.5 MB"]
    out = blast_radius.analyse(rows)
    assert out["click_only"] is False and out["findings"] == 0


# ═══ git: read-only command, hooks off, optional locks off ══════════════
def test_git_runs_read_only_with_hooks_and_locks_off(tmp_path, monkeypatch):
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    (tmp_path / "repo" / ".git" / "index").write_bytes(b"DIRC")
    (tmp_path / "repo" / "a.txt").write_text("a")
    calls = []

    class P:
        returncode, stderr = 0, b""

        def __init__(self, stdout):
            self.stdout = stdout

    def fake_run(cmd, **kw):
        calls.append((cmd, kw))
        if "rev-parse" in cmd:                                     # A1: which repository answers
            return P(str(tmp_path / "repo").replace("\\", "/").encode() + b"\n.git/index\n")
        return P(b"a.txt\0")
    monkeypatch.setattr(blast_radius.subprocess, "run", fake_run)
    rows = [{"n": 1, "decision": "asks", "change": {"kind": "move", "source": str(tmp_path / "repo" / "a.txt"),
                                                    "path": str(tmp_path / "b.txt"), "items": [["", "file", 1]]}}]
    out = blast_radius.detect_git(rows, time.monotonic() + 2)
    assert out["findings"] == 1 and len(calls) == 4
    for cmd, kw in calls:
        verb = "ls-files" if "ls-files" in cmd else "rev-parse"
        assert cmd[0] == "git" and verb in cmd and cmd[cmd.index(verb) - 4] == "-C" \
            and cmd[cmd.index(verb) - 2].startswith("--git-dir=") and cmd[cmd.index(verb) - 1].startswith("--work-tree=")
        assert not ({"add", "commit", "checkout", "reset", "rm", "mv", "stash", "clean", "update-index"} & set(cmd))
        hooks = next(c for c in cmd if c.startswith("core.hooksPath="))
        assert os.path.isdir(hooks.split("=", 1)[1]) and not os.listdir(hooks.split("=", 1)[1])
        # B2 fixes: the empty hooks folder lives in ARK's own (F6-protected) LocalAppData folder
        local = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
        assert os.path.normcase(hooks.split("=", 1)[1]) == os.path.normcase(os.path.join(local, "ARK", "empty-git-hooks"))
        from app import path_safety
        assert path_safety.is_path_hard_denied(hooks.split("=", 1)[1])[0]
        assert "core.fsmonitor=false" in cmd and "--no-optional-locks" in cmd
        assert kw["env"]["GIT_OPTIONAL_LOCKS"] == "0" and kw["shell"] is False and 0 < kw["timeout"] <= 2.0
        assert kw["stdin"] == subprocess.DEVNULL


# ═══ purity: read-only by construction ══════════════════════════════════
FORBIDDEN_NAMES = {
    "remove", "unlink", "rmdir", "removedirs", "rename", "renames", "replace", "startfile", "system", "popen",
    "kill", "killpg", "chmod", "truncate", "symlink", "link", "send2trash", "SHFileOperationW", "IFileOperation",
    "ShellExecuteW", "ShellExecuteExW", "ShellExecute", "RmShutdown", "RmRestart", "TerminateProcess",
    "OpenProcess", "PostMessageW", "SendMessageW", "DeleteFileW", "MoveFileW", "MoveFileExW", "CopyFileW",
    "WriteFile", "SetEndOfFile", "IShellLinkW", "IShellLink", "Resolve", "rmtree", "move", "copyfile", "copy2",
}
FORBIDDEN_MODULES = {"shutil", "send2trash", "win32com", "comtypes", "pythoncom", "win32api", "win32file",
                     "signal", "app.file_ops", "app.execution_boundary", "app.agent_runtime", "app.tool_registry",
                     "app.windows_control", "app.system_settings", "app.undo_journal"}


@pytest.mark.parametrize("module", ["blast_radius", "win_restart_manager", "lnk_scan"])
def test_purity_no_write_shell_or_recycle_apis_and_never_the_boundary(module):
    path = os.path.join(REPO, "app", f"{module}.py")
    tree = ast.parse(open(path, encoding="utf-8").read())
    makedirs = 0
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                [node.module or ""] + [f"{node.module}.{a.name}" for a in node.names]
            for n in names:
                assert n not in FORBIDDEN_MODULES and not any(n.startswith(m + ".") for m in FORBIDDEN_MODULES), (module, n)
        if isinstance(node, ast.Attribute):
            assert node.attr not in FORBIDDEN_NAMES, (module, node.attr)
            if node.attr == "makedirs":
                makedirs += 1
        if isinstance(node, ast.Name):
            assert node.id not in FORBIDDEN_NAMES, (module, node.id)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "open":
            mode = node.args[1].value if len(node.args) > 1 and isinstance(node.args[1], ast.Constant) else \
                next((k.value.value for k in node.keywords if k.arg == "mode"), "r")
            assert not set(str(mode)) & set("wax+"), (module, mode)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "run":
            kws = {k.arg: k.value for k in node.keywords}
            assert isinstance(kws.get("shell"), ast.Constant) and kws["shell"].value is False
            assert "timeout" in kws
    # the one folder blast_radius ever creates: the empty hooks folder for git
    assert makedirs == (1 if module == "blast_radius" else 0)
    if module == "win_restart_manager":
        used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr.startswith("Rm")}
        assert used == {"RmStartSession", "RmRegisterResources", "RmGetList", "RmEndSession"}


def test_protected_checker_matches_path_safety():
    from app import path_safety
    chk = blast_radius.protected_checker()
    for p in ["C:\\Windows\\System32\\x.dll", os.path.expanduser("~\\.ark\\policy.json"), "C:\\Program Files\\A",
              os.path.expanduser("~\\Documents\\a.txt"), os.path.join(REPO, "README.md"), "relative\\x.txt",
              "C:\\Windows", "C:\\", "C:\\Windows\\..\\Users\\x.txt", "C:\\Program Files\\..\\Windows\\y"]:
        assert chk(p)[0] == path_safety.is_path_hard_denied(p)[0], p


# ═══ click-only: any finding, through the real runtime ══════════════════
def _git_init(w):
    _git(str(w), "init", "-q")
    _git(str(w), "add", "-A")
    _git(str(w), "commit", "-q", "-m", "w")


def _finding(kind, s, w, monkeypatch, tmp_path):
    if kind == "shortcuts":
        write_lnk(str(tmp_path / "desk" / "A.lnk"), str(w / "a.txt"))
        monkeypatch.setattr(blast_radius, "shortcut_roots", lambda: [(str(tmp_path / "desk"), True)])
    elif kind == "open_files":
        monkeypatch.setattr(blast_radius, "open_files_provider",
                            lambda paths, d: {p: ["Microsoft Excel"] for p in paths if p.endswith("b.txt")})
    elif kind == "git":
        if not GIT:
            pytest.skip("git isn't installed")
        _git_init(w)
    elif kind == "sensitive":
        monkeypatch.setattr(blast_radius, "cloud_roots", lambda: [(str(w), "OneDrive")])
    return [step("move_file", source=str(w / "a.txt"), destination=str(w / "Docs")),
            step("move_file", source=str(w / "b.txt"), destination=str(w / "Docs"))] if kind != "irreversible" else \
        [step("move_file", source=str(w / "a.txt"), destination=str(w / "Docs")),
         step("close_window", process_image="notepad.exe")]


@pytest.mark.parametrize("kind", ["shortcuts", "open_files", "git", "sensitive", "irreversible"])
def test_each_finding_makes_the_whole_card_click_only(kind, pstack, monkeypatch, tmp_path):
    s, w = pstack, pstack["work"]
    (w / "Docs").mkdir()
    steps = _finding(kind, s, w, monkeypatch, tmp_path)
    task = plan_task(s, f"tidy with a {kind} finding", steps)
    req = s["mgr"].get_request(task.pending_approval_id)
    blast = req.arguments["blast"]
    assert blast["finding_kinds"] == [kind], blast
    assert req.tool_name == "approve_plan_click" and req.required_channel == "click"
    assert req.risk_level == "critical"
    with pytest.raises(ApprovalChannelError):
        s["mgr"].approve(task.pending_approval_id, channel="voice")
    v = card_view.build(req.to_dict())
    assert v["click_only"] and v["blast"]["click_only_reason"] and v["blast"]["lines"]
    assert "{" not in json.dumps(v["blast"]["lines"])                       # sentences, not data
    # per-step risk is unchanged: the moves still get their own approvals after the click
    s["mgr"].approve(task.pending_approval_id, channel="click")
    done = s["host"].resume_task(task.task_id, task.pending_approval_id)
    inner = [r for r in s["mgr"].list_requests(task_id=task.task_id) if r.tool_name == "move_file"]
    assert inner and all(r.risk_level == "medium" and r.channel == "click" for r in inner)
    assert done.status.value in ("completed", "failed", "waiting_for_approval")


def test_a_counts_only_card_stays_as_before(pstack):
    s, w = pstack, pstack["work"]
    task = plan_task(s, "tidy the work folder", cleanup_plan(w))
    req = s["mgr"].get_request(task.pending_approval_id)
    blast = req.arguments["blast"]
    assert blast["findings"] == 0 and blast["finding_kinds"] == [] and not blast["click_only"]
    assert blast["signals"]["counts"]["files"] >= 4
    assert req.tool_name == "approve_plan" and req.risk_level == "medium"
    s["mgr"].approve(task.pending_approval_id, channel="voice")                # voice may approve, as in R3
    v = card_view.build(req.to_dict())
    assert v["blast"]["lines"] == [] and v["blast"]["clean"].startswith("Checked: every step can be undone")


def test_the_card_hash_binds_the_blast_radius(pstack, monkeypatch):
    s, w = pstack, pstack["work"]
    a = plan_task(s, "tidy one", cleanup_plan(w))
    ra = s["mgr"].get_request(a.pending_approval_id)
    monkeypatch.setattr(blast_radius, "open_files_provider",
                        lambda paths, d: {p: ["Microsoft Excel"] for p in paths if p.endswith("b.txt")})
    b = plan_task(s, "tidy two", cleanup_plan(w))
    rb = s["mgr"].get_request(b.pending_approval_id)
    assert ra.arguments["digest"] == rb.arguments["digest"]              # same rows ...
    assert ra.action_hash != rb.action_hash                              # ... but the approval binds what was shown
    assert rb.arguments["blast"]["signals"]["open_files"]["lines"] == ["b.txt is open in Microsoft Excel (step 3)."]


# ═══ before each step: opened since the card -> that step pauses ════════
def test_a_file_opened_after_approval_pauses_that_step(pstack, monkeypatch):
    s, w = pstack, pstack["work"]
    task = plan_task(s, "tidy the work folder", cleanup_plan(w))
    s["mgr"].approve(task.pending_approval_id, channel="click")
    monkeypatch.setattr(blast_radius, "open_files_provider",           # Excel opens b.txt after the click
                        lambda paths, d: {p: ["Microsoft Excel"] for p in paths if p.endswith("b.txt")})
    paused = s["host"].resume_task(task.task_id, task.pending_approval_id)
    assert paused.status.value == "waiting_for_approval"
    req = s["mgr"].get_request(paused.pending_approval_id)
    assert req.tool_name == "move_file" and req.arguments["source"].endswith("b.txt")
    assert "b.txt was opened in Microsoft Excel since you approved" in req.reason
    assert (w / "Docs" / "a.txt").exists() and (w / "b.txt").exists()       # step 2 ran, step 3 didn't
    assert (w / "c.txt").exists()                                          # nothing after it ran either
    v = card_view.build(req.to_dict())
    assert v["kind"] == "drift" and any("opened in Microsoft Excel" in x for x in v["changes"] + [v["title"]])
    # approving the paused step accepts the current state; the rest runs
    s["mgr"].approve(paused.pending_approval_id, channel="click")
    done = s["host"].resume_task(task.task_id, paused.pending_approval_id)
    assert done.status.value == "completed", done.error
    assert (w / "Docs" / "b.txt").exists()


def test_a_file_already_open_on_the_card_does_not_pause_again(pstack, monkeypatch):
    s, w = pstack, pstack["work"]
    monkeypatch.setattr(blast_radius, "open_files_provider",
                        lambda paths, d: {p: ["Microsoft Excel"] for p in paths if p.endswith("b.txt")})
    task = plan_task(s, "tidy the work folder", cleanup_plan(w))
    req = s["mgr"].get_request(task.pending_approval_id)
    assert req.tool_name == "approve_plan_click"                            # shown on the card: click only
    s["mgr"].approve(task.pending_approval_id, channel="click")
    done = s["host"].resume_task(task.task_id, task.pending_approval_id)
    assert done.status.value == "completed", done.error


@pytest.mark.skipif(not WINDOWS, reason="Restart Manager is Windows only")
def test_a_real_process_opening_the_file_after_approval_pauses_it(pstack, monkeypatch):
    from app import win_restart_manager
    monkeypatch.setattr(blast_radius, "open_files_provider", win_restart_manager.open_by)
    s, w = pstack, pstack["work"]
    task = plan_task(s, "tidy the work folder", cleanup_plan(w))
    assert s["mgr"].get_request(task.pending_approval_id).tool_name == "approve_plan"
    s["mgr"].approve(task.pending_approval_id, channel="click")
    holder = start_holder([f"N:{w / 'b.txt'}"])
    try:
        paused = s["host"].resume_task(task.task_id, task.pending_approval_id)
    finally:
        stop_holder(holder)
    assert paused.status.value == "waiting_for_approval"
    req = s["mgr"].get_request(paused.pending_approval_id)
    assert "b.txt was opened in Python since you approved" in req.reason
    assert (w / "b.txt").exists() and (w / "c.txt").exists()


# ═══ B1 still works: blast radius recomputed for the narrowed subset ═════
def test_cherry_pick_recomputes_the_blast_radius_for_the_subset(pstack, monkeypatch):
    s, w = pstack, pstack["work"]
    monkeypatch.setattr(blast_radius, "open_files_provider",
                        lambda paths, d: {p: ["Microsoft Excel"] for p in paths if p.endswith("b.txt")})
    task = plan_task(s, "tidy into docs", cleanup_plan(w))
    card = s["mgr"].get_request(task.pending_approval_id).arguments
    assert card["blast"]["finding_kinds"] == ["open_files"]
    out = s["host"].select_plan_steps(task.pending_approval_id, [1, 2, 4, 5, 6], card["digest"], "click")
    new = s["mgr"].get_request(out["approval_id"])
    assert new.arguments["blast"]["findings"] == 0                           # step 3 (b.txt) unticked
    assert new.tool_name == "approve_plan_click"                             # never less strict than the full card
    assert out["approved"] and not out["changes"]


def test_a_new_finding_at_selection_time_makes_the_narrowed_card_wait(pstack, monkeypatch):
    s, w = pstack, pstack["work"]
    task = plan_task(s, "tidy into docs", cleanup_plan(w))
    card = s["mgr"].get_request(task.pending_approval_id).arguments
    assert card["blast"]["findings"] == 0
    monkeypatch.setattr(blast_radius, "open_files_provider",                # opened while the card was showing
                        lambda paths, d: {p: ["Microsoft Excel"] for p in paths if p.endswith("b.txt")})
    out = s["host"].select_plan_steps(task.pending_approval_id, [1, 2, 3, 4, 5], card["digest"], "click")
    assert not out["approved"]
    assert out["changes"] == ["New since the full card: b.txt is open in Microsoft Excel (step 3)."]
    new = s["mgr"].get_request(out["approval_id"])
    assert new.tool_name == "approve_plan_click" and new.click_only and new.status.value == "pending"
    with pytest.raises(ApprovalChannelError):
        s["mgr"].approve(out["approval_id"], channel="voice")


# ═══ the overlay and the Electron card ══════════════════════════════════
def test_overlay_and_planCard_show_the_blast_radius_in_sentences(pstack, monkeypatch, tmp_path):
    from ark.assistant.overlay import format_card_view
    s, w = pstack, pstack["work"]
    write_lnk(str(tmp_path / "desk" / "Report.lnk"), str(w / "a.txt"))
    monkeypatch.setattr(blast_radius, "shortcut_roots", lambda: [(str(tmp_path / "desk"), True)])
    monkeypatch.setattr(blast_radius, "DETECTORS", dict(blast_radius.DETECTORS,
                                                        git=lambda r, d: (_ for _ in ()).throw(RuntimeError("git missing"))))
    task = plan_task(s, "tidy the work folder", cleanup_plan(w))
    v = card_view.build(s["mgr"].get_request(task.pending_approval_id).to_dict())
    text = format_card_view(v, expanded=True)["sections"]
    assert "What else this touches" in text and "Click only, because of what else this touches and what couldn't be checked." in text
    assert "1 shortcut points at files this will move or rename, so it stops working:" in text
    assert "- Report (in desk) → a.txt (step 2)" in text
    assert "- Git: not checked (RuntimeError: git missing), so this needs a click." in text and "git-tracked" not in text
    assert "{" not in text and "'" not in text.replace("can't", "").replace("doesn't", "").replace("couldn't", "")
    src = open(os.path.join(REPO, "frontend", "src", "components", "PlanCard.tsx"), encoding="utf-8").read()
    assert "blast.not_checked" in src and "blast.lines" in src and "JSON.stringify" not in src


# ═══ p95 for a 100-step plan ════════════════════════════════════════════
def test_p95_time_for_a_100_step_plan(tmp_path, monkeypatch):
    """Real detectors on a 100-step plan: 100 files in a git repo (if git is
    installed), 500 shortcuts to scan, Restart Manager on Windows."""
    work = tmp_path / "repo"
    work.mkdir()
    for i in range(100):
        (work / f"f{i:03}.txt").write_text("x" * 100)
    if GIT:
        _git_init(work)
    for i in range(500):
        write_lnk(str(tmp_path / "desk" / f"s{i}.lnk"), str(tmp_path / "elsewhere" / f"{i}.txt"))
    monkeypatch.setattr(blast_radius, "shortcut_roots", lambda: [(str(tmp_path / "desk"), True)])
    if WINDOWS:
        from app import win_restart_manager
        monkeypatch.setattr(blast_radius, "open_files_provider", win_restart_manager.open_by)
    rows = [{"n": i + 1, "tool": "move_file", "summary": f"move f{i:03}.txt", "decision": "asks",
             "change": {"kind": "move", "source": str(work / f"f{i:03}.txt"), "path": str(work / "old" / f"f{i:03}.txt"),
                        "items": [["", "file", 100]]}} for i in range(100)]
    warm = time.perf_counter()
    first = blast_radius.analyse(rows)                       # first look: antivirus reads each new .lnk once
    cold = time.perf_counter() - warm
    print(f"B2 first (cold) run for 100 steps: {cold:.3f} s; not checked/partial: "
          f"{[k for k, v in first['signals'].items() if v['status'] != 'ok']}")
    times = []
    for _ in range(12):
        t0 = time.perf_counter()
        out = blast_radius.analyse(rows)
        times.append(time.perf_counter() - t0)
        assert out["not_checked"] == [], out["signals"]
    times.sort()
    p95 = times[int(0.95 * (len(times) - 1))]
    print(f"B2 p95 for 100 steps: {p95:.3f} s (median {times[len(times) // 2]:.3f} s, runs {len(times)})")
    if GIT:
        assert out["signals"]["git"]["findings"] == 100
    assert p95 < blast_radius.HARD_CAP_SECONDS


@pytest.mark.skipif(not WINDOWS, reason="known folders are Windows only")
def test_default_shortcut_roots_follow_a_redirected_desktop():
    """The Desktop may live in OneDrive (or elsewhere): the scan uses the
    folder Windows itself records, read-only."""
    out = subprocess.run(["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop')"],
                         capture_output=True, text=True, timeout=60).stdout.strip()
    roots = [os.path.normcase(os.path.normpath(p)) for p, _ in lnk_scan.default_roots()]
    assert os.path.normcase(os.path.normpath(out)) in roots


# ═══ B2 fixes ═══════════════════════════════════════════════════════════
# A1. Fail closed: a signal that wasn't checked (or only partly) makes the card click-only.
def _late(rows, deadline):
    time.sleep(0.4)
    return {"findings": 0, "lines": []}


@pytest.mark.parametrize("signal", ["irreversible", "shortcuts", "open_files", "git", "sensitive"])
def test_a_signal_that_times_out_makes_the_card_click_only(signal, pstack, monkeypatch):
    s, w = pstack, pstack["work"]
    (w / "Docs").mkdir()
    monkeypatch.setattr(blast_radius, "DETECTORS", dict(blast_radius.DETECTORS, **{signal: _late}))
    monkeypatch.setitem(blast_radius.BUDGETS, signal, 0.05)
    task = plan_task(s, f"tidy, {signal} times out", [step("move_file", source=str(w / "a.txt"), destination=str(w / "Docs")),
                                                     step("move_file", source=str(w / "b.txt"), destination=str(w / "Docs"))])
    req = s["mgr"].get_request(task.pending_approval_id)
    blast = req.arguments["blast"]
    assert blast["finding_kinds"] == [] and blast["unchecked_kinds"] == [signal] and blast["click_only"]
    assert req.tool_name == "approve_plan_click" and req.required_channel == "click"
    with pytest.raises(ApprovalChannelError):
        s["mgr"].approve(task.pending_approval_id, channel="voice")
    v = card_view.build(req.to_dict())
    label = blast_radius.LABELS[signal]
    assert f"{label}: not checked (timed out after 0.05 s), so this needs a click." in v["blast"]["not_checked"]
    assert v["blast"]["click_only_reason"] == "Click only, because not everything could be checked."
    assert v["risk"] == "medium" and v["needs_click"].startswith("Needs a click: ")
    assert "couldn't be fully checked" in v["needs_click"]


def test_a_partly_checked_signal_makes_the_card_click_only(tmp_path, monkeypatch):
    monkeypatch.setattr(lnk_scan, "MAX_LINKS", 5)
    for i in range(8):
        write_lnk(str(tmp_path / "desk" / f"{i}.lnk"), str(tmp_path / "x.txt"))
    monkeypatch.setattr(blast_radius, "shortcut_roots", lambda: [(str(tmp_path / "desk"), True)])
    orig = lnk_scan.scan
    monkeypatch.setattr(lnk_scan, "scan", lambda roots, deadline=None, cap=None: orig(roots, deadline, 5))
    out = blast_radius.analyse(MOVE_ROWS)
    assert out["signals"]["shortcuts"]["status"] == "partial"
    assert out["unchecked_kinds"] == ["shortcuts"] and out["click_only"] and out["finding_kinds"] == []


def test_counts_not_checked_alone_stays_voice_approvable(monkeypatch):
    def boom(rows, deadline):
        raise OSError("no sizes")
    monkeypatch.setattr(blast_radius, "DETECTORS", dict(blast_radius.DETECTORS, counts=boom))
    out = blast_radius.analyse(MOVE_ROWS)
    assert out["signals"]["counts"]["status"] == "not_checked"
    assert out["unchecked_kinds"] == [] and not out["click_only"]
    assert blast_radius.view(out)["not_checked"] == ["Size: not checked (OSError: no sizes)."]


# A2. Card wording: the real step risk, and why it needs a click. Display only.
GOLDEN = {   # recorded on the B2 commit (06a94f8), before the wording change
    "found/approve_plan": ("medium", "ask", "addc08eb977761eb037b9605ac5c178d098dc19b8abc97cd819555915dbaea17"),
    "found/approve_plan_click": ("critical", "ask", "25f2daddff8bf5ccf58173d4c911981766f6b64076dc9f3d3ee58fc504b45e8b"),
    "unchecked/approve_plan": ("medium", "ask", "cc738c8f0b3971ddc1650b97147436d84fa0a2a628d314de5101507d4a2e6db2"),
    "unchecked/approve_plan_click": ("critical", "ask", "703150d7fe9f1bb1fe94e0f0b7ee458ee9f3499203b1edd4560f3cd88c902138"),
}


def _golden_card(blast):
    rows = [{"n": 1, "tool": "move_file", "summary": "Move a.txt", "decision": "asks", "reason": "asks",
             "decided_after": None, "untrusted_target": False,
             "change": {"kind": "move", "source": "C:\\w\\a.txt", "path": "C:\\w\\Docs\\a.txt",
                        "items": [["C:\\w\\a.txt", "file", 5]]}},
            {"n": 2, "tool": "recycle_file", "summary": "Recycle b.txt", "decision": "asks", "reason": "asks",
             "decided_after": None, "untrusted_target": False,
             "change": {"kind": "recycle", "path": "C:\\w\\b.txt", "eligible": True, "items": [["C:\\w\\b.txt", "file", 3]]}}]
    return {"steps": rows, "counts": {"move/rename": 1, "recycle": 1}, "affected": {"folders": ["C:\\w"]},
            "tainted": False, "max_risk": "medium", "digest": "0123456789abcdef", "blast": blast}


GOLDEN_BLAST = {
    "found": {"version": 1, "signals": {"open_files": {"status": "ok", "findings": 1,
              "lines": ["a.txt is open in Microsoft Excel (step 1)."],
              "items": [{"path": "C:\\w\\a.txt", "apps": ["Microsoft Excel"], "holders": 1, "step": 1}]}},
              "findings": 1, "finding_kinds": ["open_files"], "click_only": True, "not_checked": [], "elapsed_ms": 10},
    "unchecked": {"version": 1, "signals": {"open_files": {"status": "not_checked", "findings": 0, "lines": [],
                  "reason": "took longer than its 2.5 s budget"}},
                  "findings": 0, "finding_kinds": [], "click_only": False, "not_checked": ["open_files"],
                  "elapsed_ms": 2500},
}


def test_card_wording_leaves_the_hashed_approval_and_engine_decision_unchanged():
    import copy
    from app.approval_manager import ApprovalManager, calculate_action_hash
    from app.permission_engine import PermissionEngine
    from app.tool_registry import build_plan_approval_tools
    tools = {t.definition.name: t.definition for t in build_plan_approval_tools()}
    assert tools["approve_plan"].risk_level.value == "medium"
    assert tools["approve_plan_click"].risk_level.value == "critical"         # the tool's rating is unchanged
    eng = PermissionEngine()
    for label, blast in GOLDEN_BLAST.items():
        for name in ("approve_plan", "approve_plan_click"):
            args = _golden_card(copy.deepcopy(blast))
            d = tools[name]
            dec = eng.evaluate(d, args, {"task_id": "t-golden"})
            want_risk, want_dec, want_hash = GOLDEN[f"{label}/{name}"]
            assert (d.risk_level.value, dec.decision.value) == (want_risk, want_dec)
            assert calculate_action_hash("t-golden", name, d.capability, d.risk_level.value, args) == want_hash
            # building the card's view never touches the hashed arguments
            mgr = ApprovalManager()
            req = mgr.create_request("t-golden", name, d.capability, d.risk_level.value, args, "r",
                                     click_only=name == "approve_plan_click")
            before = copy.deepcopy(req.arguments)
            v = card_view.build(req.to_dict())
            assert req.arguments == before and req.action_hash == want_hash
            if name == "approve_plan_click":
                assert req.risk_level == "critical" and v["risk"] == "medium"         # shown: the real step risk
                assert v["needs_click"].startswith("Needs a click: ")


def test_click_only_card_shows_the_step_risk_not_critical(pstack, monkeypatch):
    s, w = pstack, pstack["work"]
    (w / "Docs").mkdir()
    monkeypatch.setattr(blast_radius, "open_files_provider",
                        lambda paths, d: {p: ["Microsoft Excel"] for p in paths if p.endswith("b.txt")})
    task = plan_task(s, "tidy, b is open", [step("move_file", source=str(w / "a.txt"), destination=str(w / "Docs")),
                                            step("move_file", source=str(w / "b.txt"), destination=str(w / "Docs"))])
    req = s["mgr"].get_request(task.pending_approval_id)
    assert req.tool_name == "approve_plan_click" and req.risk_level == "critical"
    v = card_view.build(req.to_dict())
    assert v["risk"] == "medium" and v["needs_click"] == "Needs a click: it also touches open files."
    from ark.assistant.overlay import format_card_view
    text = format_card_view(v)["sections"]
    assert text.startswith("Needs a click: it also touches open files.") and "CRITICAL" not in text
    src = open(os.path.join(REPO, "frontend", "src", "components", "PlanCard.tsx"), encoding="utf-8").read()
    assert "view.risk || approval.risk_level" in src and "view.needs_click" in src
    osrc = open(os.path.join(REPO, "ark", "assistant", "overlay.py"), encoding="utf-8").read()
    assert 'view.get("risk") or approval.get("risk_level")' in osrc
    # a plan with a real HIGH step still says HIGH
    high = card_view._plan_risk({"max_risk": "high"}, True)
    assert high == ("high", "Needs a click: a step is HIGH risk.")


# A3. The open-file line says what it can and can't see.
def test_open_file_check_says_only_apps_that_keep_files_open():
    out = blast_radius.analyse(MOVE_ROWS)
    assert out["signals"]["open_files"]["status"] == "ok"
    note = "Only apps that keep files open (like Excel or Word) can be detected."
    v = blast_radius.view(out)
    assert v["note"] == note
    from ark.assistant.overlay import format_card_view
    assert note in format_card_view({"blast": v})["sections"]
    out["signals"]["open_files"] = {"status": "not_checked", "lines": [], "findings": 0, "reason": "x"}
    assert blast_radius.view(out)["note"] == ""                     # didn't run: no claim about what it saw


# A5. Screenshot runs never show the account name.
def test_screenshot_workspace_has_no_account_name(tmp_path, monkeypatch):
    sys.path.insert(0, os.path.join(REPO, "scripts"))
    import screenshot_workspace as sw
    monkeypatch.setenv("USERNAME", "someone")
    assert sw.shows_account("C:\\Users\\someone\\AppData\\Local\\Temp\\x")
    assert sw.shows_account("D:\\stuff\\someone\\x") and not sw.shows_account("C:\\ARK-shots\\ark-b3-x")
    monkeypatch.setenv("ARK_SHOT_ROOT", "C:\\Users\\someone\\shots")
    with pytest.raises(ValueError):
        sw.make("ark-b3")
    root = tmp_path / "shots"
    if sw.shows_account(str(root)):               # pytest's tmp folder is under the profile on Windows
        monkeypatch.setattr(sw, "shows_account", lambda p: False)
    monkeypatch.setenv("ARK_SHOT_ROOT", str(root))
    p = sw.make("ark-b3")
    assert os.path.isdir(p) and os.path.dirname(p) == str(root)
    with pytest.raises(ValueError):
        sw.remove(str(tmp_path))                  # outside the root: refused
    sw.remove(p)
    assert not os.path.exists(p)
    js = open(os.path.join(REPO, "electron", "screenshotHarness.js"), encoding="utf-8").read()
    # savePage checks the whole page; saveRect checks the captured card's text (B3)
    assert "await assertNoAccountName(win);" in js and "await assertNoAccountName(win, selector);" in js
    assert "saveRect(win, file, await b1Rect(win, tag), `.plan-card[data-b1=\"${tag}\"]`)" in js
