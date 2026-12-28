"""Branch B2: blast radius. After the plan preview and before the card is
shown, code works out what else the plan touches:

  counts        files and folders touched, and bytes        (not a finding)
  irreversible  steps that can't be undone                   (finding)
  shortcuts     .lnk shortcuts whose target the plan moves   (finding)
  open_files    files the plan moves that an app has open    (finding)
  git           git-tracked files the plan moves or recycles (finding;
                untracked and ignored files are reported, not findings)
  sensitive     cloud-sync roots, profile roots, .ssh, key files, protected
                folders                                       (finding)

The result goes into the plan card's arguments, so the approval is bound to
what the user saw. Any finding makes the card click-only (decision 1 in
docs/proposal_branch.md). Nothing here decides anything in the permission
engine or the policy floor.

Read-only: no file writes, no recycle or shell-execute APIs, no process
control, never the Execution Boundary. Git runs only `ls-files` with
GIT_OPTIONAL_LOCKS=0, hooks pointed at an empty folder and fsmonitor off.

Time budget: 1 s target, 3 s hard cap. Each detector runs in its own thread
with its own budget; one that runs out of time or fails shows "not checked"
with the reason, never zero."""
from __future__ import annotations

import os
import subprocess
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

TARGET_SECONDS = 1.0
HARD_CAP_SECONDS = 3.0
BUDGETS = {"counts": 0.5, "irreversible": 1.0, "sensitive": 1.5, "shortcuts": 2.0, "open_files": 2.5, "git": 2.5}
SIGNALS = ("counts", "irreversible", "shortcuts", "open_files", "git", "sensitive")
FINDING_SIGNALS = ("irreversible", "shortcuts", "open_files", "git", "sensitive")
MAX_FILES = 2000            # files expanded from the plan's rows
MAX_ITEMS = 50              # items kept per signal on the card
GIT_TIMEOUT = 2.0
KEY_SUFFIXES = (".kdbx", ".pem", ".ppk", ".pfx", ".p12", ".key")
KEY_NAMES = ("wallet.dat",)
PROFILE_FOLDERS = ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos")
FILE_KINDS = ("move", "recycle", "copy", "file_create", "dir_create")


# ── paths from the card rows ────────────────────────────────────────────
def _n(p: str) -> str:
    return os.path.normcase(os.path.normpath(p))


def _inside(p: str, root: str) -> bool:
    p, root = _n(p), _n(root)
    return p == root or p.startswith(root.rstrip("\\/") + os.sep)


def _change(row: Dict[str, Any]) -> Dict[str, Any]:
    c = row.get("change") or {}
    return c.get("tentative") or c


def _live(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [r for r in rows if isinstance(r, dict) and r.get("decision") != "refused"]


def step_files(change: Dict[str, Any], cap: int = MAX_FILES) -> List[str]:
    """The existing files a move, rename or recycle takes away from where
    they are (the folder itself plus every file under it)."""
    c = change.get("tentative") or change
    if c.get("kind") not in ("move", "recycle"):
        return []
    base = c.get("source") if c.get("kind") == "move" else c.get("path")
    if not isinstance(base, str):
        return []
    out = []
    for item in c.get("items") or [["", "file", None]]:
        rel, kind = item[0], item[1]
        if kind == "file":
            out.append(os.path.normpath(os.path.join(base, rel)) if rel else base)
            if len(out) >= cap:
                break
    return out


def _sources(rows) -> List[Tuple[int, str, str]]:
    """(step, path, kind) for every path a step moves, renames or recycles."""
    out = []
    for r in _live(rows):
        c = _change(r)
        if c.get("kind") == "move" and isinstance(c.get("source"), str):
            out.append((r.get("n"), c["source"], "move"))
        elif c.get("kind") == "recycle" and isinstance(c.get("path"), str):
            out.append((r.get("n"), c["path"], "recycle"))
    return out


def _all_paths(rows, include_refused: bool = False) -> List[Tuple[int, str, str]]:
    """(step, path, role) for sources and destinations of every live step
    (and of refused ones too, with include_refused)."""
    out = []
    for r in (rows if include_refused else _live(rows)):
        if include_refused:                  # a refused step's preview may be just a "problem": use its arguments
            for key in ("path", "source", "destination", "original_path"):
                v = (r.get("_args") or {}).get(key)
                if isinstance(v, str) and v:
                    out.append((r.get("n"), v, "source" if key != "destination" else "path"))
        c = _change(r)
        if c.get("kind") not in FILE_KINDS:
            continue
        if isinstance(c.get("source"), str):
            out.append((r.get("n"), c["source"], "source"))
        if isinstance(c.get("path"), str):
            out.append((r.get("n"), c["path"], "path" if c.get("kind") != "recycle" else "source"))
    return out


def _moved_files(rows, cap: int = MAX_FILES) -> List[Tuple[int, str]]:
    out = []
    for r in _live(rows):
        for p in step_files(r.get("change") or {}, cap - len(out)):
            out.append((r.get("n"), p))
        if len(out) >= cap:
            break
    return out


def _name(p: str) -> str:
    return os.path.basename(p.rstrip("\\/")) or p


def _size(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n} bytes" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} TB"


def _plural(n: int, word: str, words: Optional[str] = None) -> str:
    return f"{n} {word if n == 1 else (words or word + 's')}"


def _steps(ns) -> str:
    ns = sorted({n for n in ns if isinstance(n, int)})
    if not ns:
        return ""
    if len(ns) == 1:
        return f"step {ns[0]}"
    return "steps " + ", ".join(map(str, ns[:-1])) + f" and {ns[-1]}"


# ── providers (tests replace these) ─────────────────────────────────────
def shortcut_roots() -> List[Tuple[str, bool]]:
    from app import lnk_scan
    return lnk_scan.default_roots()


def open_files_provider(paths: List[str], deadline: float) -> Dict[str, List[str]]:
    from app import win_restart_manager
    return win_restart_manager.open_by(paths, deadline)


def _reg_values(hive, key: str) -> List[Tuple[str, Any]]:
    import winreg
    out = []
    try:
        with winreg.OpenKey(hive, key) as k:
            i = 0
            while True:
                try:
                    name, value, _ = winreg.EnumValue(k, i)
                except OSError:
                    break
                out.append((name, value))
                i += 1
    except OSError:
        pass
    return out


def _reg_subkeys(hive, key: str) -> List[str]:
    import winreg
    out = []
    try:
        with winreg.OpenKey(hive, key) as k:
            i = 0
            while True:
                try:
                    out.append(winreg.EnumKey(k, i))
                except OSError:
                    break
                i += 1
    except OSError:
        pass
    return out


def _provider_of(name: str) -> str:
    low = name.lower()
    for key, label in (("onedrive", "OneDrive"), ("dropbox", "Dropbox"), ("googledrive", "Google Drive"),
                       ("drivefs", "Google Drive"), ("icloud", "iCloud Drive"), ("box", "Box")):
        if key in low:
            return label
    return "a cloud-sync folder"


def cloud_roots() -> List[Tuple[str, str]]:
    """(folder, provider) for cloud-sync roots: the Windows sync-root
    registry (OneDrive, Dropbox, Google Drive and others that use it),
    OneDrive's own account keys and environment variables, and Dropbox's
    info.json. Read-only."""
    if os.name != "nt":
        return []
    import json
    import winreg
    found: Dict[str, Tuple[str, str]] = {}

    def add(path, provider):
        if isinstance(path, str) and path and os.path.isabs(path):
            found.setdefault(_n(path), (os.path.normpath(path), provider))

    base = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\SyncRootManager"
    for sub in _reg_subkeys(winreg.HKEY_LOCAL_MACHINE, base):
        for _sid, value in _reg_values(winreg.HKEY_LOCAL_MACHINE, rf"{base}\{sub}\UserSyncRoots"):
            add(value, _provider_of(sub))
    for acct in _reg_subkeys(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\OneDrive\Accounts"):
        for name, value in _reg_values(winreg.HKEY_CURRENT_USER, rf"Software\Microsoft\OneDrive\Accounts\{acct}"):
            if name == "UserFolder":
                add(value, "OneDrive")
    for var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        add(os.environ.get(var), "OneDrive")
    for env in ("APPDATA", "LOCALAPPDATA"):
        info = os.path.join(os.environ.get(env, ""), "Dropbox", "info.json")
        try:
            with open(info, "r", encoding="utf-8") as f:     # read-only
                data = json.load(f)
            for v in data.values():
                if isinstance(v, dict):
                    add(v.get("path"), "Dropbox")
        except (OSError, ValueError):
            pass
    return list(found.values())


def profile_roots() -> List[str]:
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    if not home or not os.path.isabs(home):
        return []
    return [home] + [os.path.join(home, f) for f in PROFILE_FOLDERS]


def bin_quota(root: str) -> Optional[Dict[str, Any]]:
    """{"enabled", "max_bytes"} for the Recycle Bin on the drive at `root`,
    read from the registry (as Windows decides it), or None if unknown."""
    if os.name != "nt":
        return None
    import ctypes
    import winreg
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for name, value in _reg_values(hive, r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"):
            if name == "NoRecycleFiles" and value == 1:
                return {"enabled": False, "why": "a Windows policy turns the Recycle Bin off"}
    buf = ctypes.create_unicode_buffer(64)
    guid = None
    if ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW(ctypes.c_wchar_p(root), buf, 64):
        v = buf.value
        guid = v[v.find("{"):v.find("}") + 1] if "{" in v else None
    nuke = max_mb = None
    if guid:
        for name, value in _reg_values(winreg.HKEY_CURRENT_USER,
                                       rf"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume\{guid}"):
            if name == "NukeOnDelete":
                nuke = value
            elif name == "MaxCapacity":
                max_mb = value
    if nuke == 1:
        return {"enabled": False, "why": "the Recycle Bin is turned off for this drive"}
    if max_mb is not None:
        return {"enabled": True, "max_bytes": int(max_mb) * 1024 * 1024}
    total = ctypes.c_ulonglong(0)
    if ctypes.windll.kernel32.GetDiskFreeSpaceExW(ctypes.c_wchar_p(root), None, ctypes.byref(total), None):
        return {"enabled": True, "max_bytes": int(total.value * 0.05)}     # Windows' default: about 5%
    return None


def protected_checker() -> Callable[[str], Tuple[bool, str]]:
    """path_safety.is_path_hard_denied's rule with the hard-denied roots
    resolved once per analysis (resolving them per path costs ~5 ms each).
    Fails closed like path_safety: an unresolvable path counts as protected."""
    from app import path_safety
    roots = []
    for raw in path_safety._candidate_hard_denied_roots():
        try:
            roots.append((path_safety._normalize(raw), raw))
        except Exception:
            continue

    dirs: Dict[str, str] = {}

    def resolve(path: str) -> str:
        # same result as path_safety._normalize, but each folder is resolved once: the
        # full resolve per path runs only when the last part is itself a link or junction
        full = os.path.abspath(path)
        try:
            st = os.lstat(full)
            if os.path.islink(full) or getattr(st, "st_file_attributes", 0) & 0x400:   # REPARSE_POINT
                return path_safety._normalize(full)
        except OSError:
            pass
        parent, name = os.path.split(full)
        if not name:
            return path_safety._normalize(full)
        if parent not in dirs:
            dirs[parent] = path_safety._normalize(parent)
        return os.path.normcase(os.path.join(dirs[parent], name))

    def check(path: str) -> Tuple[bool, str]:
        try:
            resolved = resolve(path)
        except Exception as e:
            return True, f"couldn't resolve {path} ({type(e).__name__})"
        for root, raw in roots:
            if resolved == root or resolved.startswith(root + os.sep):
                return True, f"in a hard-excluded location ({raw})"
        return False, ""
    return check


# ── detectors ───────────────────────────────────────────────────────────
def detect_counts(rows, deadline) -> Dict[str, Any]:
    files = folders = size = 0
    for r in _live(rows):
        c = _change(r)
        kind = c.get("kind")
        if kind == "file_create":
            files += 1
            size += int(c.get("size") or 0)
        elif kind == "dir_create":
            folders += 1
        elif kind in ("move", "copy", "recycle"):
            items = c.get("items")
            if not items:
                files += 1
                continue
            for item in items:
                if item[1] == "file":
                    files += 1
                    size += int(item[2] or 0)
                elif item[1] == "dir":
                    folders += 1
    parts = [_plural(files, "file")] + ([_plural(folders, "folder")] if folders else [])
    line = " and ".join(parts) + (f", {_size(size)}" if size else "")
    return {"files": files, "folders": folders, "bytes": size, "lines": [line] if files or folders else []}


def detect_irreversible(rows, deadline) -> Dict[str, Any]:
    clouds = cloud_roots()
    items, quotas = [], {}
    for r in _live(rows):
        n, c = r.get("n"), _change(r)
        kind = c.get("kind")
        if kind in ("close", "unpreviewable") or c.get("irreversible"):
            what = str(r.get("summary") or r.get("tool") or "this step").rstrip(".")
            text = (f"Step {n} {c['irreversible_text']}." if isinstance(c.get("irreversible_text"), str)
                    else f"Step {n} ({what}) can't be undone.")
            items.append({"step": n, "kind": "no_inverse", "text": text})
            continue
        if kind == "recycle" and isinstance(c.get("path"), str):
            path = c["path"]
            size = sum(int(i[2] or 0) for i in c.get("items") or [] if i[1] == "file")
            root = os.path.splitdrive(path)[0] + "\\"
            if root not in quotas:
                quotas[root] = bin_quota(root)
            q = quotas[root]
            drive = os.path.splitdrive(path)[0] or root
            if q is not None and not q.get("enabled", True):
                items.append({"step": n, "kind": "bin_off", "text": f"Step {n} recycles {_name(path)}, but "
                              f"{q.get('why') or 'the Recycle Bin is off'} on {drive}, so Windows would delete it "
                              "permanently."})
            elif (q is not None and size > int(q.get("max_bytes") or 0)) or \
                    (c.get("eligible") is False and "bigger" in str(c.get("reason") or "")):
                items.append({"step": n, "kind": "over_quota", "text": f"Step {n} recycles {_name(path)} "
                              f"({_size(size)}), which is bigger than the Recycle Bin on {drive} holds, so Windows "
                              "would delete it permanently."})
        if kind == "move" and isinstance(c.get("source"), str) and isinstance(c.get("path"), str):
            for root, provider in clouds:
                if _inside(c["source"], root) and not _inside(c["path"], root):
                    items.append({"step": n, "kind": "cloud_move", "text": f"Step {n} moves {_name(c['source'])} "
                                  f"out of {provider}; it disappears from your other devices, and putting it back "
                                  "may not restore their copies."})
                    break
    lines = ([f"{_plural(len(items), 'step')} can't be undone:"] if items else []) + [i["text"] for i in items]
    return {"items": items[:MAX_ITEMS], "steps": sorted({i["step"] for i in items if isinstance(i["step"], int)}),
            "lines": lines, "findings": len(items)}


def detect_shortcuts(rows, deadline) -> Dict[str, Any]:
    from app import lnk_scan
    moved = _sources(rows)
    if not moved:
        return {"items": [], "lines": [], "findings": 0, "scanned": 0}
    folders = []
    for _, p, _k in moved:
        d = os.path.dirname(p)
        if d and (d, False) not in folders:
            folders.append((d, False))
    roots = folders + [r for r in shortcut_roots() if r not in folders]
    res = lnk_scan.scan(roots, deadline)
    by_path: Dict[str, Tuple[int, str]] = {}
    for n, src, kind in moved:
        by_path.setdefault(_n(src), (n, kind))
    hits = []
    for lnk, target in res["links"]:
        if not target:
            continue
        p = _n(target)
        while True:                       # the target itself, or a folder it is in, is moved/recycled
            if p in by_path:
                n, kind = by_path[p]
                hits.append({"link": lnk, "target": target, "step": n, "kind": kind})
                break
            parent = os.path.dirname(p)
            if parent == p:
                break
            p = parent
    verb = "move or rename" if any(h["kind"] == "move" for h in hits) else "recycle"
    lines = ([f"{_plural(len(hits), 'shortcut')} point{'s' if len(hits) == 1 else ''} at files this will {verb}, "
              f"so {'it stops' if len(hits) == 1 else 'they stop'} working:"] if hits else [])
    lines += [f"{_name(h['link'])[:-4]} (in {_name(os.path.dirname(h['link']))}) → {_name(h['target'])} "
              f"(step {h['step']})" for h in hits[:MAX_ITEMS]]
    out = {"items": hits[:MAX_ITEMS], "lines": lines, "findings": len(hits), "scanned": res["scanned"]}
    if not res["complete"]:
        out["partial"] = (f"only the first {res['scanned']} shortcuts were checked"
                          if res["scanned"] >= lnk_scan.MAX_LINKS else "the scan ran out of time")
    return out


def detect_open_files(rows, deadline) -> Dict[str, Any]:
    files = _moved_files(rows)
    if not files:
        return {"items": [], "lines": [], "findings": 0, "checked": 0}
    held = open_files_provider([p for _, p in files], deadline)
    by_path = {_n(p): (n, p) for n, p in files}
    items = []
    for p, apps in held.items():
        n, orig = by_path.get(_n(p), (None, p))
        items.append({"path": orig, "apps": sorted(set(apps)), "holders": len(apps), "step": n})
    items.sort(key=lambda i: (i["step"] or 0, i["path"]))
    lines = [f"{_name(i['path'])} is open in {' and '.join(i['apps'])} (step {i['step']})." for i in items[:MAX_ITEMS]]
    return {"items": items[:MAX_ITEMS], "lines": lines, "findings": len(items), "checked": len(files)}


_HOOKS_DIR: Optional[str] = None


def _empty_hooks_dir() -> str:
    """An empty folder for core.hooksPath, so no repository hook can run:
    %LOCALAPPDATA%/ARK/empty-git-hooks (inside ARK's own F6-protected root,
    so no agent tool can put a hook there; refused if anything is in it)."""
    global _HOOKS_DIR
    if _HOOKS_DIR is None:
        local = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
        path = os.path.join(local, "ARK", "empty-git-hooks")
        os.makedirs(path, exist_ok=True)      # the one folder this module ever creates: empty, for hooksPath
        _HOOKS_DIR = path
    if os.listdir(_HOOKS_DIR):
        raise RuntimeError("the empty hooks folder isn't empty")
    return _HOOKS_DIR


def _git_env() -> Dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "", "LC_ALL": "C"})
    return env


class GitUnchecked(RuntimeError):
    """A git answer that can't be trusted as complete: the repo shows as
    "not checked" with this reason, never as "0 tracked"."""


def _run_git(root: str, args: List[str], deadline: float, check: bool = True) -> Optional[bytes]:
    """One read-only git command in `root`. Returns stdout only when git
    exited 0; anything else (non-zero exit, a lock, a time-out, no time
    left) raises GitUnchecked with the reason. With check=False a non-zero
    exit returns None instead (a time-out or a failure to run still raises)."""
    remaining = deadline - time.monotonic()
    if remaining <= 0.05:
        raise GitUnchecked("git ran out of time")
    # --git-dir/--work-tree: no repository discovery. Under heavy I/O, git's
    # discovery was seen to pass over an intact nested .git and answer for the
    # OUTER repository (A1); naming the repository means git uses this one or fails.
    cmd = ["git", "-c", f"core.hooksPath={_empty_hooks_dir()}", "-c", "core.fsmonitor=false",
           "-c", "core.untrackedCache=false", "--no-optional-locks", "-C", root,
           f"--git-dir={os.path.join(root, '.git')}", f"--work-tree={root}", *args]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=min(GIT_TIMEOUT, max(0.05, remaining)),
                              env=_git_env(), stdin=subprocess.DEVNULL, shell=False,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise GitUnchecked("git timed out")
    except OSError as e:
        raise GitUnchecked(f"git couldn't run ({type(e).__name__})")
    if proc.returncode != 0:
        if not check:
            return None
        msg = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        raise GitUnchecked(msg[0][:160] if msg else f"git exited with {proc.returncode}")
    return proc.stdout


def _parse_z(out: bytes) -> List[str]:
    """NUL-separated paths from `git ls-files -z`, parsed in full: every
    record ends with NUL and decodes as UTF-8, or GitUnchecked."""
    if not out:
        return []
    if not out.endswith(b"\0"):
        raise GitUnchecked("git's answer was cut short")
    try:
        return [p for p in out[:-1].decode("utf-8", "strict").split("\0")]
    except UnicodeDecodeError:
        raise GitUnchecked("git's answer couldn't be read")


def _git_ls(root: str, rels: List[str], mode: List[str], deadline: float) -> set:
    out = set()
    chunk: List[str] = []
    length = 0
    batches = []
    for r in rels:
        if length + len(r) > 7000 and chunk:
            batches.append(chunk)
            chunk, length = [], 0
        chunk.append(r)
        length += len(r) + 3
    if chunk:
        batches.append(chunk)
    for batch in batches:
        for attempt in (1, 2):
            try:
                stdout = _run_git(root, ["ls-files", "-z", *mode, "--", *batch], deadline)
                break
            except GitUnchecked as e:
                # a file another program (often antivirus) holds for a moment: one retry; a second
                # failure is reported, never hidden
                if attempt == 2 or "Permission denied" not in str(e) or deadline - time.monotonic() < 0.3:
                    raise
                time.sleep(0.1)
        out |= {_n(os.path.join(root, p)) for p in _parse_z(stdout) if p}
    return out


LAST_GIT_MISMATCH: List[Any] = []


def _check_repo(root: str, deadline: float) -> None:
    """Before trusting "0 tracked":
    - git must answer for this repository (the innermost one), not for an
      outer one it fell back to (a nested repo whose .git git can't read for
      a moment makes git walk up to the parent repo);
    - a repository with commits must have its index file (git reads a
      missing index as empty, which would make every file look untracked).
    A brand-new repository with no commits and no index has nothing tracked."""
    lines = _run_git(root, ["rev-parse", "--show-toplevel", "--git-path", "index"],
                     deadline).decode("utf-8", "replace").splitlines()
    if len(lines) != 2 or not lines[0].strip():
        raise GitUnchecked("git's answer couldn't be read")
    if _n(os.path.normpath(lines[0].strip())) != _n(root):
        LAST_GIT_MISMATCH[:] = [root, lines]        # diagnostics only (the A1 repro log); never on a card
        raise GitUnchecked(f"git answered for a different repository than {_name(root)}")
    index = os.path.join(root, lines[1].strip())
    if not os.path.isfile(index):
        if _run_git(root, ["rev-parse", "-q", "--verify", "HEAD"], deadline, check=False) is None:
            return                                  # no commits yet: an empty index is the truth
        raise GitUnchecked(f"git's index for {_name(root)} is missing")


def _repo_of(path: str, cache: Dict[str, Optional[str]]) -> Optional[str]:
    d = os.path.dirname(os.path.normpath(path))
    walked = []
    while d:
        key = _n(d)
        if key in cache:
            root = cache[key]
            break
        walked.append(key)
        if os.path.exists(os.path.join(d, ".git")):
            root = d
            break
        parent = os.path.dirname(d)
        if parent == d:
            root = None
            break
        d = parent
    else:
        root = None
    for k in walked:
        cache[k] = root
    return root


def detect_git(rows, deadline) -> Dict[str, Any]:
    files = [(n, p) for n, p in _moved_files(rows) if os.sep + ".git" + os.sep not in _n(p) + os.sep]
    cache: Dict[str, Optional[str]] = {}
    repos: Dict[str, List[Tuple[int, str]]] = {}
    for n, p in files:
        root = _repo_of(p, cache)
        if root:
            repos.setdefault(root, []).append((n, p))
    out_repos, lines, findings, failed = [], [], 0, []
    for root, members in sorted(repos.items()):
        rels = [os.path.relpath(p, root) for _, p in members]
        try:
            _check_repo(root, deadline)
            tracked = _git_ls(root, rels, ["--cached"], deadline)
            others = _git_ls(root, rels, ["--others", "--exclude-standard"], deadline)
            ignored = _git_ls(root, rels, ["--others", "--ignored", "--exclude-standard"], deadline)
            # fail closed: "0 tracked" only when git accounted for every file it was asked about
            missing = [p for _, p in members if os.path.exists(p) and _n(p) not in tracked | others | ignored]
            if missing:
                raise GitUnchecked(f"git didn't account for {_plural(len(missing), 'file')} "
                                   f"(for example {_name(missing[0])})")
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
            failed.append(f"{_name(root)}: {e}")
            continue
        t = [(n, p) for n, p in members if _n(p) in tracked]
        u = [(n, p) for n, p in members if _n(p) not in tracked and _n(p) in others]
        i = [(n, p) for n, p in members if _n(p) not in tracked and _n(p) not in others and _n(p) in ignored]
        out_repos.append({"root": root, "name": _name(root), "tracked": len(t), "untracked": len(u), "ignored": len(i),
                          "tracked_steps": sorted({n for n, _ in t if isinstance(n, int)}),
                          "tracked_files": [p for _, p in t][:MAX_ITEMS]})
        findings += len(t)
        if t:
            lines.append(f"{_plural(len(t), 'file is', 'files are')} tracked in git repo {_name(root)} "
                         f"({_steps(n for n, _ in t)}); git will show {'it' if len(t) == 1 else 'them'} as deleted.")
        if u:
            lines.append(f"{_plural(len(u), 'untracked file')} in git repo {_name(root)} (git doesn't keep a copy).")
        if i:
            lines.append(f"{_plural(len(i), 'file')} git ignores in repo {_name(root)}.")
    out = {"repos": out_repos, "lines": lines, "findings": findings, "checked": len(files)}
    if failed:
        if not out_repos:
            raise RuntimeError("; ".join(failed)[:200])
        out["partial"] = "couldn't check " + "; ".join(failed)[:200]
    return out


def detect_sensitive(rows, deadline) -> Dict[str, Any]:
    clouds = cloud_roots()
    profiles = {_n(p): p for p in profile_roots()}
    items: List[Dict[str, Any]] = []
    seen = set()

    def add(kind, step, path, text, provider=None):
        key = (kind, step, _n(path))
        if key not in seen:
            seen.add(key)
            items.append({"kind": kind, "step": step, "path": path, "text": text, "provider": provider})

    protected = protected_checker()
    for n, p, role in _all_paths(rows, include_refused=True):     # a protected step is already refused
        bad, _why = protected(p)
        if bad:
            add("protected", n, p, f"Step {n} touches {_name(p)} in a protected folder (ARK refuses it).")
    for n, p, role in _all_paths(rows):
        if _n(p) in profiles and role == "source":
            add("profile", n, p, f"Step {n} moves your {_name(p)} folder itself.")
        if ".ssh" in _n(p).split(os.sep):
            add("ssh", n, p, f"Step {n} touches {_name(p)} in your .ssh folder (SSH keys).")
    in_cloud: Dict[Tuple[str, str], List[int]] = {}
    for r in _live(rows):
        c = _change(r)
        if c.get("kind") not in FILE_KINDS:
            continue
        n = r.get("n")
        for p in [c.get("source"), c.get("path")]:
            if not isinstance(p, str):
                continue
            for root, provider in clouds:
                if _inside(p, root):
                    in_cloud.setdefault((root, provider), []).append(n)
                    break
    for (root, provider), ns in in_cloud.items():
        add("cloud", min(ns), root, f"{_steps(ns).capitalize()} change{'s' if len(set(ns)) == 1 else ''} files in "
            f"{provider}; the change syncs to your other devices.", provider)
    for n, p in _moved_files(rows) + [(r.get("n"), _change(r).get("path")) for r in _live(rows)
                                     if _change(r).get("kind") in ("file_create", "copy")
                                     and isinstance(_change(r).get("path"), str)]:
        name = _name(p).lower()
        if name.endswith(KEY_SUFFIXES) or name in KEY_NAMES or (name.startswith("id_") and "." not in name[3:]) \
                or (name.startswith("id_") and name.endswith(".pub")):
            add("key_file", n, p, f"Step {n} touches {_name(p)}, a key or password file.")
    items.sort(key=lambda i: (i["step"] or 0, i["kind"]))
    return {"items": items[:MAX_ITEMS], "lines": [i["text"] for i in items[:MAX_ITEMS]], "findings": len(items)}


DETECTORS: Dict[str, Callable[[List[Dict[str, Any]], float], Dict[str, Any]]] = {
    "counts": detect_counts, "irreversible": detect_irreversible, "shortcuts": detect_shortcuts,
    "open_files": detect_open_files, "git": detect_git, "sensitive": detect_sensitive,
}
LABELS = {"counts": "Size", "irreversible": "Undo", "shortcuts": "Shortcuts", "open_files": "Open files",
          "git": "Git", "sensitive": "Sensitive folders"}
CLEAN = {"irreversible": "every step can be undone", "shortcuts": "no shortcuts point at what this moves",
         "open_files": "none of these files is open in another app", "git": "no git-tracked files",
         "sensitive": "nothing in cloud-sync, protected or key folders"}


# ── running them ────────────────────────────────────────────────────────
def analyse(rows: List[Dict[str, Any]], budgets: Optional[Dict[str, float]] = None,
            hard_cap: Optional[float] = None, step_args: Optional[Dict[int, Dict[str, Any]]] = None) -> Dict[str, Any]:
    """The blast radius of the card rows. Every signal has a status: "ok",
    "partial" (checked, but not all of it; the reason says what) or
    "not_checked" (with the reason). Never raises."""
    budgets = dict(BUDGETS, **(budgets or {}))
    cap = HARD_CAP_SECONDS if hard_cap is None else hard_cap
    rows = [dict(r, _args=(step_args or {}).get(r.get("n"))) if step_args else r
            for r in rows or [] if isinstance(r, dict)]
    start = time.monotonic()
    results: Dict[str, Any] = {}
    threads = {}
    open_files_done = threading.Event()
    # A1 root cause: while the Restart Manager queries a repository's own .git files
    # (a plan that moves a whole repo), git's reads of them can fail for a moment, and
    # git then said "not a repository" or answered for the OUTER one. So when the plan
    # moves .git files, git runs only after the open-files check (within git's budget).
    git_waits = any(os.sep + ".git" + os.sep in _n(p) + os.sep for _, p in _moved_files(rows))

    def run(name):
        try:
            if name == "git" and git_waits and not open_files_done.wait(
                    max(0.0, start + 0.85 * min(budgets[name], cap) - time.monotonic())):
                raise TimeoutError("waited for the open-files check")
            # the detector's own deadline comes a little before its budget ends, so a slow
            # scan returns what it has ("partly checked") instead of nothing
            results[name] = ("ok", DETECTORS[name](rows, start + 0.85 * min(budgets[name], cap)))
        except TimeoutError as e:
            results[name] = ("timeout", str(e))
        except Exception as e:          # a detector that fails shows "not checked", never zero
            results[name] = ("error", f"{type(e).__name__}: {e}"[:200])
        finally:
            if name == "open_files":
                open_files_done.set()

    for name in SIGNALS:
        t = threading.Thread(target=run, args=(name,), name=f"blast-{name}", daemon=True)
        threads[name] = t
        t.start()
    for name in SIGNALS:
        limit = start + min(budgets[name], cap)
        threads[name].join(max(0.0, limit - time.monotonic()))
    signals: Dict[str, Any] = {}
    for name in SIGNALS:
        got = results.get(name)
        if got is None:
            signals[name] = {"status": "not_checked", "lines": [], "findings": 0,
                             "reason": f"timed out after {min(budgets[name], cap):g} s"}
        elif got[0] == "timeout":
            signals[name] = {"status": "not_checked", "lines": [], "findings": 0,
                             "reason": f"timed out: {got[1] or 'over budget'}"}
        elif got[0] == "error":
            signals[name] = {"status": "not_checked", "lines": [], "findings": 0, "reason": got[1]}
        else:
            body = dict(got[1])
            status = "partial" if body.get("partial") else "ok"
            body.setdefault("findings", 0)
            body.setdefault("lines", [])
            signals[name] = dict(body, status=status, reason=body.pop("partial", None))
    kinds = [s for s in FINDING_SIGNALS if signals[s]["status"] != "not_checked" and signals[s]["findings"] > 0]
    # fail closed (B2 fixes): a signal that wasn't checked, or only partly, could be hiding a
    # finding, so it makes the card click-only too. Counts and bytes never do.
    unchecked = [s for s in FINDING_SIGNALS if signals[s]["status"] in ("not_checked", "partial")]
    return {"version": 1, "signals": signals, "findings": sum(signals[s]["findings"] for s in kinds),
            "finding_kinds": kinds, "unchecked_kinds": unchecked, "click_only": bool(kinds or unchecked),
            "not_checked": [s for s in SIGNALS if signals[s]["status"] == "not_checked"],
            "elapsed_ms": int((time.monotonic() - start) * 1000)}


# ── the card's text ─────────────────────────────────────────────────────
def view(blast: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Plain sentences for the card: findings, what wasn't checked (and
    why), and which checks came back clean. No raw data."""
    if not isinstance(blast, dict) or not isinstance(blast.get("signals"), dict):
        return None
    sig = blast["signals"]
    lines, not_checked, clean = [], [], []
    counts = sig.get("counts") or {}
    size_line = (counts.get("lines") or [None])[0] if counts.get("status") != "not_checked" else None
    for name in FINDING_SIGNALS:
        s = sig.get(name) or {}
        status = s.get("status")
        if status == "not_checked":
            not_checked.append(f"{LABELS[name]}: not checked ({s.get('reason') or 'no reason given'}), "
                               "so this needs a click.")
            continue
        if s.get("findings"):
            lines.extend(str(x) for x in s.get("lines") or [])
        elif name in ("git",) and s.get("lines"):
            lines.extend(str(x) for x in s.get("lines") or [])      # untracked / ignored: informational
        elif status == "ok":
            clean.append(CLEAN[name])
        if status == "partial":
            not_checked.append(f"{LABELS[name]}: partly checked ({s.get('reason')}), so this needs a click.")
    if counts.get("status") == "not_checked":
        not_checked.insert(0, f"{LABELS['counts']}: not checked ({counts.get('reason') or 'no reason given'}).")
    found = bool(blast.get("finding_kinds"))
    unchecked = bool(blast.get("unchecked_kinds"))
    why = ("of what else this touches and what couldn't be checked" if found and unchecked
           else "of what else this touches" if found else "not everything could be checked")
    opened = (sig.get("open_files") or {}).get("status") in ("ok", "partial")
    return {"title": "What else this touches", "size": size_line, "lines": lines, "not_checked": not_checked,
            "clean": ("Checked: " + "; ".join(clean) + ".") if clean else "",
            # the open-file check only sees apps that hold a file open (Restart Manager)
            "note": "Only apps that keep files open (like Excel or Word) can be detected." if opened else "",
            "click_only_reason": (f"Click only, because {why}." if blast.get("click_only") else "")}


# ── before each step: has a file been opened since the card? ────────────
def baseline_for(change: Dict[str, Any], blast: Optional[Dict[str, Any]]) -> Optional[Dict[str, List[str]]]:
    """{file: [apps that had it open when the card was shown]} for the files
    a step moves or recycles; None for a step that moves no files."""
    files = step_files(change or {}, 200)
    if not files:
        return None
    sig = ((blast or {}).get("signals") or {}).get("open_files") or {}
    known = {_n(i["path"]): list(i.get("apps") or []) for i in sig.get("items") or [] if isinstance(i, dict)}
    return {p: known.get(_n(p), []) for p in files}


def newly_open(baseline: Dict[str, List[str]], deadline_s: float = 1.0) -> List[str]:
    """Plain sentences for files an app opened since the card ("budget.xlsx
    was opened in Excel since you approved"). Empty when nothing new, or
    when Restart Manager can't be asked (the card already said so)."""
    if not isinstance(baseline, dict) or not baseline:
        return []
    try:
        held = open_files_provider(list(baseline), time.monotonic() + deadline_s)
    except Exception:
        return []
    by = {_n(p): v for p, v in baseline.items()}
    out = []
    for p, apps in sorted(held.items()):
        new = sorted(set(apps) - set(by.get(_n(p), [])))
        if new:
            out.append(f"{_name(p)} was opened in {' and '.join(new)} since you approved")
    return out
