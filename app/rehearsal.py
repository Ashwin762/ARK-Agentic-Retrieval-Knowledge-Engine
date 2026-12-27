"""Branch B3: rehearsal on a shadow copy (docs/proposal_branch.md section 3).

Before the plan card is shown, ARK runs the plan's REAL file handlers
(app.file_ops: create_file, create_folder, copy_file, move_file,
rename_file, recycle_file) against a throwaway shadow of the affected paths
and shows the resulting folder tree. If the rehearsal disagrees with the
preview, the card says where, and the plan can only be approved step by step.

The shadow lives in %LOCALAPPDATA%\\ARK\\rehearsal\\<task_id>\\ (ARK_REHEARSAL_ROOT
overrides the parent, for tests), inside ARK's F6-protected folder, so no
agent tool can read or write it. It holds:

  v\\<drive letter>\\...   the mirrored paths, at the same relative places
  bin\\                    the shadow Recycle Bin

Only the affected paths are mirrored: each step's source and destination,
the folders involved, and the names already in those folders (for collision
numbering). A file the plan only moves, renames or recycles becomes a
SPARSE STUB: marked sparse before its end of file is set, so it has the
real name, size, timestamps and attributes and no content and takes no disk
space. A file whose bytes the plan needs (a copy, a cross-volume move with
its hash check) is a real copy, within the caps; on ReFS / Dev Drive, a
block clone when the volume allows it. Nothing links to the user's files:
no hard links, symlinks or junctions are ever created. A cloud placeholder
is never read (that would download it): it gets a stub, and a step that
needs its bytes is "not rehearsed".

The handlers run with app.file_ops' sandbox set for this context only:
every path is remapped into the shadow, a guard raises if any resolved path
(after symlink and junction resolution) falls outside the shadow root, and
the Recycle Bin is the shadow's bin folder. Rehearsal never goes through
the Execution Boundary and never writes the audit log, the undo journal, the
ledger, notifications or approvals (the handlers don't write them either;
the boundary does, for real runs).

Afterwards the shadow is diffed by file ID (not name): added, moved,
renamed and recycled items, set against the preview's prediction step by
step. The shadow is then removed by a cleanup that refuses any path outside
the rehearsal root. This is ARK's own scratch housekeeping, not a tool; the
delete rule for agent tools is unaffected.

Caps: 256 MB of real copies, 2,000 entries, 10 s. Over a cap, the steps up
to it are rehearsed and the card says "rehearsed N of M steps".
"""

import ctypes
import ntpath
import os
import shutil
import stat
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

MAX_COPY_BYTES = 256 * 1024 * 1024
MAX_ENTRIES = 2000
TIME_CAP_SECONDS = 10.0
STALE_SECONDS = 24 * 3600
MAX_TREE_NODES = 400
AUTO_MIN_STEPS = 10
MODES = ("automatic", "always", "never")

REHEARSABLE = ("create_file", "create_folder", "copy_file", "move_file", "rename_file", "recycle_file")
FILE_TOOLS_NOT_REHEARSED = ("restore_from_recycle_bin",)   # changes files; can't be rehearsed (no shadow bin item)
PATH_ARGUMENTS = ("path", "source", "destination", "original_path")

FILE_ATTRIBUTE_READONLY, FILE_ATTRIBUTE_HIDDEN, FILE_ATTRIBUTE_SYSTEM = 0x1, 0x2, 0x4
FILE_ATTRIBUTE_ARCHIVE, FILE_ATTRIBUTE_NORMAL, FILE_ATTRIBUTE_SPARSE_FILE = 0x20, 0x80, 0x200
FILE_ATTRIBUTE_REPARSE_POINT, FILE_ATTRIBUTE_OFFLINE, FILE_ATTRIBUTE_NOT_CONTENT_INDEXED = 0x400, 0x1000, 0x2000
FILE_ATTRIBUTE_RECALL_ON_OPEN, FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x40000, 0x400000
PLACEHOLDER_ATTRS = FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_RECALL_ON_OPEN | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
COPY_ATTRS = (FILE_ATTRIBUTE_READONLY | FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM | FILE_ATTRIBUTE_ARCHIVE
              | FILE_ATTRIBUTE_NOT_CONTENT_INDEXED)
FSCTL_SET_SPARSE = 0x000900C4
FSCTL_DUPLICATE_EXTENTS_TO_FILE = 0x00098344


class Unavailable(Exception):
    """Rehearsal can't run here (not Windows, or no sparse files on the drive)."""


class CapHit(Exception):
    def __init__(self, cap: str, text: str):
        super().__init__(text)
        self.cap = cap


class Placeholder(Exception):
    """A cloud placeholder whose bytes would have to be downloaded."""


class GuardError(Exception):
    """A path outside the shadow root."""


# ── where ─────────────────────────────────────────────────────────────────
def rehearsal_root() -> str:
    override = os.environ.get("ARK_REHEARSAL_ROOT")
    if override:
        return os.path.abspath(override)
    local = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return os.path.join(local, "ARK", "rehearsal")


def _real(p: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(p)))


def _inside(root: str, p: str, strict: bool = True) -> bool:
    r, q = _real(root), _real(p)
    return q.startswith(r + os.sep) or (not strict and q == r)


def _safe_name(task_id: str) -> str:
    keep = "".join(ch for ch in str(task_id or "task") if ch.isalnum() or ch in "-_")
    return (keep or "task")[:40]


# ── cleanup (ARK's own scratch; refuses anything outside the root) ──────
def _remove_tree(path: str) -> None:
    root = rehearsal_root()
    if not _inside(root, path):
        raise GuardError(f"refusing to remove {path}: it isn't inside the rehearsal folder")

    def writable(func, target, _exc):
        if not _inside(root, target):
            raise GuardError(f"refusing to touch {target}")
        os.chmod(target, stat.S_IWRITE)
        func(target)
    shutil.rmtree(path, onexc=writable)


def cleanup_stale(max_age: float = STALE_SECONDS) -> List[str]:
    """Removes shadows left behind (a crash mid-rehearsal) older than
    `max_age` seconds. Called at startup. Returns what it removed."""
    root = rehearsal_root()
    removed = []
    try:
        entries = list(os.scandir(root))
    except OSError:
        return removed
    now = time.time()
    for e in entries:
        try:
            if e.is_dir(follow_symlinks=False) and now - e.stat(follow_symlinks=False).st_mtime > max_age:
                _remove_tree(e.path)
                removed.append(e.path)
        except (OSError, GuardError):
            continue
    return removed


# ── Windows helpers (ctypes; imported lazily) ───────────────────────────
_K32 = None


def _k32():
    global _K32
    if sys.platform != "win32":
        raise Unavailable("rehearsal needs Windows")
    if _K32 is None:
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.restype = wintypes.HANDLE
        k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                  wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        k.DeviceIoControl.restype = wintypes.BOOL
        k.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                      wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
        k.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong, wintypes.LPVOID, wintypes.DWORD]
        k.SetEndOfFile.argtypes = [wintypes.HANDLE]
        k.SetFileTime.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.LPVOID, wintypes.LPVOID]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.SetFileAttributesW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
        k.GetCompressedFileSizeW.restype = wintypes.DWORD
        k.GetCompressedFileSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        k.GetVolumeInformationW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
                                            ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
                                            ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR, wintypes.DWORD]
        _K32 = k
    return _K32


INVALID_HANDLE = ctypes.c_void_p(-1).value
GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
CREATE_NEW, OPEN_EXISTING = 1, 3


class _FileTime(ctypes.Structure):
    _fields_ = [("lo", ctypes.c_uint32), ("hi", ctypes.c_uint32)]


def _filetime(ns: int) -> _FileTime:
    v = ns // 100 + 116444736000000000
    return _FileTime(v & 0xFFFFFFFF, v >> 32)


def allocated_bytes(path: str) -> int:
    """Bytes the file actually takes on disk (0 for a sparse stub)."""
    from ctypes import wintypes
    k = _k32()
    hi = wintypes.DWORD(0)
    lo = k.GetCompressedFileSizeW(path, ctypes.byref(hi))
    return (hi.value << 32) + lo


def _volume(path: str) -> Tuple[Optional[int], str]:
    """(serial number, file system name) of the volume holding `path`."""
    from ctypes import wintypes
    k = _k32()
    root = ntpath.splitdrive(os.path.abspath(path))[0] + "\\"
    serial = wintypes.DWORD(0)
    fs = ctypes.create_unicode_buffer(32)
    if not k.GetVolumeInformationW(root, None, 0, ctypes.byref(serial), None, None, fs, 32):
        return None, ""
    return serial.value, fs.value


def _open_new(path: str):
    k = _k32()
    h = k.CreateFileW(path, GENERIC_WRITE | GENERIC_READ, 0, None, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, None)
    if h in (None, INVALID_HANDLE):
        raise OSError(ctypes.get_last_error(), f"couldn't create {os.path.basename(path)} in the shadow")
    return h


def _set_times(h, st) -> None:
    born = getattr(st, "st_birthtime_ns", None) or st.st_ctime_ns
    c, a, w = _filetime(born), _filetime(st.st_atime_ns), _filetime(st.st_mtime_ns)
    _k32().SetFileTime(h, ctypes.byref(c), ctypes.byref(a), ctypes.byref(w))


def _set_attrs(path: str, st) -> None:
    attrs = (getattr(st, "st_file_attributes", 0) or 0) & COPY_ATTRS
    _k32().SetFileAttributesW(path, attrs or FILE_ATTRIBUTE_NORMAL)


def make_stub(path: str, st) -> None:
    """A sparse stub at `path` (inside the shadow) with the size, timestamps
    and attributes of `st`: marked sparse BEFORE the end of file is set, so
    no disk space is allocated. No content."""
    k = _k32()
    from ctypes import wintypes
    h = _open_new(path)
    try:
        ret = wintypes.DWORD(0)
        if not k.DeviceIoControl(h, FSCTL_SET_SPARSE, None, 0, None, 0, ctypes.byref(ret), None):
            raise Unavailable("this drive can't hold sparse files, so ARK can't build a free shadow on it")
        if st.st_size:
            if not k.SetFilePointerEx(h, st.st_size, None, 0) or not k.SetEndOfFile(h):
                raise OSError(ctypes.get_last_error(), "couldn't size the stub")
        _set_times(h, st)
    finally:
        k.CloseHandle(h)
    _set_attrs(path, st)


class _DuplicateExtents(ctypes.Structure):
    _fields_ = [("FileHandle", ctypes.c_void_p), ("SourceFileOffset", ctypes.c_longlong),
                ("TargetFileOffset", ctypes.c_longlong), ("ByteCount", ctypes.c_longlong)]


def _try_block_clone(real: str, shadow: str, st) -> bool:
    """FSCTL_DUPLICATE_EXTENTS_TO_FILE on ReFS / Dev Drive, when the real file
    and the shadow share the volume: instant and copy-on-write. False (and
    nothing left behind) when it isn't possible; the caller then copies."""
    src_vol, fs = _volume(real)
    dst_vol, _ = _volume(shadow)
    if fs.upper() != "REFS" or src_vol is None or src_vol != dst_vol:
        return False
    k = _k32()
    from ctypes import wintypes
    src = k.CreateFileW(real, GENERIC_READ, 1, None, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None)
    if src in (None, INVALID_HANDLE):
        return False
    ok = False
    dst = None
    try:
        dst = _open_new(shadow)
        cluster = 64 * 1024                       # ReFS clusters are 4 or 64 KB; 64 KB covers both
        count = (st.st_size + cluster - 1) // cluster * cluster
        ret = wintypes.DWORD(0)
        if k.SetFilePointerEx(dst, st.st_size, None, 0) and k.SetEndOfFile(dst):
            data = _DuplicateExtents(src, 0, 0, count)
            ok = bool(k.DeviceIoControl(dst, FSCTL_DUPLICATE_EXTENTS_TO_FILE, ctypes.byref(data),
                                        ctypes.sizeof(data), None, 0, ctypes.byref(ret), None))
        if ok:
            _set_times(dst, st)
    finally:
        k.CloseHandle(src)
        if dst is not None:
            k.CloseHandle(dst)
    if not ok:
        try:
            os.remove(shadow) if _inside(rehearsal_root(), shadow) else None
        except OSError:
            pass
        return False
    _set_attrs(shadow, st)
    return True


def _read_real(path: str):
    """The one place rehearsal opens a user's file: read-only, for a real copy."""
    return open(path, "rb")


def copy_real(real: str, shadow: str, st) -> str:
    """A real copy of `real` at `shadow` (block clone where possible). Never
    for a cloud placeholder. Returns "clone" or "copy"."""
    if (getattr(st, "st_file_attributes", 0) or 0) & PLACEHOLDER_ATTRS:
        raise Placeholder(real)
    if _try_block_clone(real, shadow, st):
        return "clone"
    with _read_real(real) as src, open(shadow, "xb") as dst:
        for chunk in iter(lambda: src.read(1024 * 1024), b""):
            dst.write(chunk)
    k = _k32()
    h = k.CreateFileW(shadow, 0x100, 7, None, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None)   # FILE_WRITE_ATTRIBUTES
    if h not in (None, INVALID_HANDLE):
        try:
            _set_times(h, st)
        finally:
            k.CloseHandle(h)
    _set_attrs(shadow, st)
    return "copy"


# ── the shadow ──────────────────────────────────────────────────────────
class Shadow:
    """The shadow folder, its path mapping, and the file_ops sandbox."""

    def __init__(self, task_id: str):
        self.parent = rehearsal_root()
        self.root = os.path.join(self.parent, _safe_name(task_id))
        if os.path.exists(self.root):
            _remove_tree(self.root)            # a previous rehearsal of the same task
        os.makedirs(self.root)
        self.root_real = _real(self.root)
        self.vol = os.path.join(self.root, "v")
        self.bin = os.path.join(self.root, "bin")
        os.mkdir(self.vol)
        os.mkdir(self.bin)
        self.recycled = 0

    # path mapping
    def to_shadow(self, real: str) -> str:
        p = os.path.abspath(real)
        drive, rest = ntpath.splitdrive(p)
        if len(drive) != 2 or drive[1] != ":":
            raise GuardError(f"{real} isn't on a drive letter")
        return os.path.join(self.vol, drive[0].upper(), rest.lstrip("\\/"))

    def real_path(self, shadow: str) -> str:
        q = os.path.normcase(os.path.abspath(shadow))
        v = os.path.normcase(self.vol) + os.sep
        if not q.startswith(v):
            return shadow
        rest = os.path.abspath(shadow)[len(self.vol) + 1:]
        letter, _, tail = rest.partition(os.sep)
        return f"{letter}:\\{tail}"

    # the file_ops sandbox
    def check_path(self, resolved: str, name: str = "path") -> None:
        q = os.path.normcase(os.path.realpath(resolved))
        if not q.startswith(self.root_real + os.sep):
            from app.file_ops import FileOpError
            raise FileOpError(f"Rehearsal guard: {name} resolved outside the shadow ({resolved}).")

    def recycle(self, path: str) -> Dict[str, Any]:
        from app import file_ops
        ok, reason = file_ops.can_recycle(path, real_path=self.real_path(path))
        if not ok:
            raise file_ops.FileOpError(reason)
        fp = file_ops.fingerprint(path)
        self.recycled += 1
        target = os.path.join(self.bin, f"$R{self.recycled}{os.path.splitext(path)[1]}")
        self.check_path(path)
        self.check_path(target)
        os.rename(path, target)
        return {"bin_path": target, "fingerprint": fp}


# ── which steps, and what each needs ────────────────────────────────────
def _change(row: Dict[str, Any]) -> Dict[str, Any]:
    c = row.get("change") or {}
    return c.get("tentative") or c


def _file_row(row: Dict[str, Any]) -> bool:
    return row.get("tool") in REHEARSABLE and row.get("decision") in ("asks", "runs")


def wanted(rows: List[Dict[str, Any]], mode: str) -> Tuple[bool, str]:
    """Decision 2. (rehearse?, why) for these card rows in this mode."""
    if not any(_file_row(r) for r in rows):
        return False, "no file steps"
    if mode == "never":
        return False, "turned off in Settings"
    if mode == "always":
        return True, "always (Settings)"
    if len(rows) >= AUTO_MIN_STEPS:
        return True, f"{len(rows)} steps"
    if any(_change(r).get("kind") == "recycle" for r in rows):
        return True, "a step recycles"
    if any(_change(r).get("cross_volume") for r in rows):
        return True, "a step moves to another drive"
    return False, "a short plan with no recycle or move to another drive"


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(p))


def _arg_paths(args: Dict[str, Any]) -> List[str]:
    out = []
    for k in PATH_ARGUMENTS:
        v = args.get(k)
        if isinstance(v, str) and v.strip():
            v = v.strip().strip('"')
            if os.path.isabs(v):
                out.append(os.path.abspath(v))
    return out


def _drive_ok(path: str) -> Optional[str]:
    """None if the real drive under `path` can be rehearsed, else why not."""
    from app import file_ops
    if path.startswith("\\\\"):
        return "it's on a network share"
    root = ntpath.splitdrive(path)[0] + "\\"
    try:
        if file_ops._drive_type(root) != file_ops.DRIVE_FIXED:
            return "it's on a drive ARK can't probe (removable or network)"
    except Exception:
        return "ARK couldn't tell what kind of drive it is"
    return None


def _free_bytes(path: str) -> Optional[int]:
    try:
        return shutil.disk_usage(ntpath.splitdrive(path)[0] + "\\").free
    except OSError:
        return None


def plan_needs(rows: List[Dict[str, Any]], step_args: Dict[int, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """For each row, what the shadow must hold before the plan runs (in the
    ORIGINAL state): folders whose names matter, items, items whose bytes
    are needed, folders to mirror whole. Uses the card's own predicted
    changes to follow items through the plan (app.preview.World), and never
    reads a file's content (the dry runs' fingerprints would)."""
    from app import preview
    world = preview.World()
    out = []
    for row in rows:
        n = row.get("n")
        args = step_args.get(n) or {}
        c = _change(row)
        need = {"n": n, "listings": set(), "items": set(), "bytes": set(), "whole": set(), "skip": None}
        out.append(need)
        if not _file_row(row) or row.get("decided_after"):
            continue
        paths = _arg_paths(args) + [p for p in (c.get("path"), c.get("source")) if isinstance(p, str)]
        for p in paths:
            for q in (p, os.path.dirname(p)):
                real = world.real(q)
                if real and os.path.isdir(real):
                    need["listings"].add(real)
                if real and os.path.lexists(real):
                    need["items"].add(real)
            # the folders above: existence only
            parent = os.path.dirname(p)
            while parent and parent != os.path.dirname(parent):
                real = world.real(parent)
                if real and os.path.isdir(real):
                    need["items"].add(real)
                parent = os.path.dirname(parent)
        source = c.get("source") if row.get("tool") in ("move_file", "copy_file") else c.get("path")
        if row.get("tool") in ("move_file", "copy_file", "recycle_file", "rename_file") and isinstance(source, str):
            real = world.real(source)
            if real and os.path.isdir(real) and row.get("tool") != "rename_file":
                need["whole"].add(real)
            for rel, kind, _ in c.get("items") or []:
                if kind != "file":
                    continue
                real_f = world.real(os.path.normpath(os.path.join(source, rel)) if rel else source)
                if not real_f:
                    continue
                need["items"].add(real_f)
                if row.get("tool") == "copy_file" or c.get("cross_volume"):
                    need["bytes"].add(real_f)
        for p in paths:
            why = _drive_ok(p)
            if why:
                need["skip"] = f"previewed only: {why}"
        if c.get("cross_volume") and isinstance(c.get("path"), str):
            total = sum(s or 0 for _, k, s in c.get("items") or [] if k == "file")
            free = _free_bytes(c["path"])
            if free is not None and total > free:
                need["no_space"] = f"there isn't enough free space on {ntpath.splitdrive(c['path'])[0]}"
        _advance(world, c)
    return out


def _advance(world, c: Dict[str, Any]) -> None:
    """Applies a card row's predicted change to the overlay (no disk reads
    of content; the change already lists the items)."""
    k = c.get("kind")
    items = [tuple(i) for i in c.get("items") or [] if isinstance(i, (list, tuple)) and len(i) == 3]
    try:
        if k == "file_create":
            world.add(c["path"], "file", c.get("size"))
        elif k == "dir_create":
            world.add(c["path"], "dir", None)
        elif k == "copy":
            world.add_tree(c["path"], items)
        elif k == "move":
            from app.preview import _n
            if _n(c["path"]) == _n(c["source"]):          # a case-only rename: the same item, renamed in place
                from app.preview import _case_rename
                _case_rename(world, c["source"], c["path"], items)
            else:
                world.add_tree(c["path"], items, source=c["source"])
                if not c.get("source_kept"):
                    world.drop(c["source"])
        elif k == "recycle" and c.get("eligible"):
            world.drop(c["path"])
    except (KeyError, TypeError):
        pass


# ── building the shadow ─────────────────────────────────────────────────
class _Builder:
    def __init__(self, shadow: Shadow, deadline: float, bytes_wanted: set):
        self.s = shadow
        self.deadline = deadline
        self.bytes_wanted = bytes_wanted      # needed by the steps mirrored so far (grows step by step)
        self.copied_keys: set = set()
        self.done: set = set()
        self.listed: set = set()
        self.entries = 0
        self.copied = 0
        self.placeholders: set = set()
        self.clones = 0
        self.stubs = 0
        self.copies = 0

    def _tick(self) -> None:
        if time.monotonic() > self.deadline:
            raise CapHit("time", f"the {TIME_CAP_SECONDS:g} s time cap")
        if self.entries >= MAX_ENTRIES:
            raise CapHit("entries", f"the {MAX_ENTRIES:,}-entry cap")

    def _dirs_down_to(self, real_dir: str) -> None:
        chain = []
        p = os.path.abspath(real_dir)
        while p and p != os.path.dirname(p):
            chain.append(p)
            p = os.path.dirname(p)
        for d in reversed(chain):
            key = _norm(d)
            if key in self.done:
                continue
            self._tick()
            target = self.s.to_shadow(d)
            self.s.check_path(target)
            os.makedirs(target, exist_ok=True)
            self.done.add(key)
            self.entries += 1

    def _upgrade(self, real: str, key: str) -> None:
        """A stub made earlier (for a folder listing) whose bytes a later step
        needs: replaced by a real copy, before any step runs."""
        st = os.lstat(real)
        attrs = getattr(st, "st_file_attributes", 0) or 0
        if attrs & PLACEHOLDER_ATTRS:
            self.placeholders.add(key)
            return
        if self.copied + st.st_size > MAX_COPY_BYTES:
            raise CapHit("bytes", f"the {MAX_COPY_BYTES // (1024 * 1024)} MB copy cap")
        target = self.s.to_shadow(real)
        self.s.check_path(target)
        _k32().SetFileAttributesW(target, FILE_ATTRIBUTE_NORMAL)
        os.remove(target)
        how = copy_real(real, target, st)
        self.copied += st.st_size
        self.copied_keys.add(key)
        self.clones += how == "clone"
        self.copies += how == "copy"
        self.stubs -= 1

    def item(self, real: str) -> None:
        key = _norm(real)
        if key in self.done:
            if key in self.bytes_wanted and key not in self.copied_keys and key not in self.placeholders \
                    and os.path.isfile(real) and not os.path.islink(real):
                self._upgrade(real, key)
            return
        try:
            st = os.lstat(real)
        except OSError:
            return
        self._dirs_down_to(os.path.dirname(real))
        if key in self.done:
            return
        self._tick()
        target = self.s.to_shadow(real)
        self.s.check_path(target)
        attrs = getattr(st, "st_file_attributes", 0) or 0
        if stat.S_ISDIR(st.st_mode) or (attrs & FILE_ATTRIBUTE_REPARSE_POINT and os.path.isdir(real)):
            os.makedirs(target, exist_ok=True)      # a junction or folder link becomes a plain empty folder
        elif key in self.bytes_wanted and not attrs & FILE_ATTRIBUTE_REPARSE_POINT:
            if attrs & PLACEHOLDER_ATTRS:
                self.placeholders.add(key)
                make_stub(target, st)
                self.stubs += 1
            else:
                if self.copied + st.st_size > MAX_COPY_BYTES:
                    raise CapHit("bytes", f"the {MAX_COPY_BYTES // (1024 * 1024)} MB copy cap")
                how = copy_real(real, target, st)
                self.copied += st.st_size
                self.copied_keys.add(key)
                self.clones += how == "clone"
                self.copies += how == "copy"
        else:
            make_stub(target, st)
            self.stubs += 1
        self.done.add(key)
        self.entries += 1

    def listing(self, real_dir: str) -> None:
        key = _norm(real_dir)
        if key in self.listed:
            return
        self.item(real_dir)
        try:
            names = sorted(os.listdir(real_dir))
        except OSError:
            return
        for name in names:
            self.item(os.path.join(real_dir, name))
        self.listed.add(key)

    def whole(self, real_dir: str) -> None:
        self.listing(real_dir)
        for base, dirs, files in os.walk(real_dir):
            for d in list(dirs):
                full = os.path.join(base, d)
                attrs = getattr(os.lstat(full), "st_file_attributes", 0) or 0
                if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
                    dirs.remove(d)                  # never follow a link out of the folder
                    self.item(full)
                else:
                    self.listing(full)
            for f in files:
                self.item(os.path.join(base, f))


# ── the tree, by file ID ────────────────────────────────────────────────
def _snapshot(top: str) -> Dict[int, Tuple[str, str, Optional[int], int]]:
    """file ID -> (path, kind, size, parent file ID) for everything under top."""
    out: Dict[int, Tuple[str, str, Optional[int], int]] = {}
    ids = {os.path.normcase(top): os.lstat(top).st_ino}
    for base, dirs, files in os.walk(top):
        pid = ids.get(os.path.normcase(base), 0)
        for name in dirs + files:
            full = os.path.join(base, name)
            try:
                st = os.lstat(full)
            except OSError:
                continue
            isdir = stat.S_ISDIR(st.st_mode)
            ids[os.path.normcase(full)] = st.st_ino
            out[st.st_ino] = (full, "dir" if isdir else "file", None if isdir else st.st_size, pid)
    return out


def tree_diff(shadow: Shadow, before: Dict[int, Any], after: Dict[int, Any], binned: Dict[int, Any]) -> Dict[str, Any]:
    """Added, moved, renamed and recycled items (top-level ones only: what
    a moved folder carries along isn't listed again)."""
    added, added_all, moved, renamed, recycled, gone = [], [], [], [], [], []
    for fid, (path, kind, size, pid) in after.items():
        if fid not in before:
            added_all.append((shadow.real_path(path), kind))
            if pid in before or pid not in after:       # its folder isn't new itself
                added.append((shadow.real_path(path), kind))
            continue
        bpath, _, _, bpid = before[fid]
        if bpath == path:
            continue
        if bpid != pid:
            moved.append((shadow.real_path(bpath), shadow.real_path(path), kind))
        elif os.path.basename(bpath) != os.path.basename(path):
            renamed.append((shadow.real_path(bpath), shadow.real_path(path), kind))
    bin_top = os.path.normcase(shadow.bin)
    for fid, (path, kind, size, pid) in binned.items():
        if fid in before and os.path.normcase(os.path.dirname(path)) == bin_top:
            recycled.append((shadow.real_path(before[fid][0]), kind))
    for fid, (path, kind, size, pid) in before.items():
        if fid not in after and fid not in binned and before.get(pid) is not None and pid in after:
            gone.append(shadow.real_path(path))
    return {"added": sorted(added), "added_all": sorted(added_all), "moved": sorted(moved),
            "renamed": sorted(renamed), "recycled": sorted(recycled), "gone": sorted(gone)}


def _common_root(paths: List[str]) -> Optional[str]:
    paths = [os.path.normpath(p) for p in paths if isinstance(p, str) and ntpath.splitdrive(p)[0]]
    if not paths:
        return None
    try:
        root = os.path.commonpath(paths)
    except ValueError:
        return None
    return root


def build_tree(shadow: Shadow, after: Dict[int, Any], diff: Dict[str, Any], listed: set,
               focus: List[str]) -> Dict[str, Any]:
    """The folder tree after the plan, under the common folder of what the
    plan touches: flat nodes with depth (folded in the UI), each folder with
    a file count; added, moved, renamed items marked; recycled items listed
    under the Recycle Bin."""
    marks: Dict[str, Tuple[str, str]] = {}
    for p, kind in diff.get("added_all") or diff["added"]:
        marks[_norm(p)] = ("added", "")
    for a, b, kind in diff["moved"]:
        marks[_norm(b)] = ("moved", a)
    for a, b, kind in diff["renamed"]:
        marks[_norm(b)] = ("renamed", a)
    root = _common_root(focus + [p for p, _ in diff["added"]] + [b for _, b, _ in diff["moved"] + diff["renamed"]]
                        + [p for p, _ in diff["recycled"]])
    if root and os.path.splitext(root)[1] and not any(_norm(root) == _norm(shadow.real_path(p))
                                                       for p, k, _, _ in after.values() if k == "dir"):
        root = os.path.dirname(root)
    entries = []
    if root:
        for fid, (spath, kind, size, pid) in after.items():
            real = shadow.real_path(spath)
            rel = os.path.relpath(real, root) if _norm(real).startswith(_norm(root) + os.sep) else None
            if rel is None:
                continue
            entries.append((rel, kind, size, real))
    entries.sort(key=lambda e: [x.casefold() for x in e[0].split(os.sep)])
    files_under: Dict[str, int] = {}
    for rel, kind, size, real in entries:
        if kind == "file":
            parts = rel.split(os.sep)
            for k in range(len(parts)):
                key = os.sep.join(parts[:k])
                files_under[key] = files_under.get(key, 0) + 1
    nodes = []
    for rel, kind, size, real in entries:
        mark, src = marks.get(_norm(real), ("", ""))
        node = {"path": rel.replace(os.sep, "/"), "name": os.path.basename(rel), "depth": rel.count(os.sep),
                "kind": kind, "mark": mark}
        if src:
            node["from"] = (os.path.relpath(src, root) if _norm(src).startswith(_norm(root) + os.sep) else src).replace(os.sep, "/")
        if kind == "dir":
            node["files"] = files_under.get(rel, 0)
            node["listed"] = _norm(real) in listed or bool(mark)
        nodes.append(node)
    marked = {n["path"] for n in nodes if n["mark"]}
    keep_paths = set()
    for p in marked:
        parts = p.split("/")
        for k in range(1, len(parts) + 1):
            keep_paths.add("/".join(parts[:k]))
    more = 0
    if len(nodes) > MAX_TREE_NODES:
        kept = [n for n in nodes if n["path"] in keep_paths or n["depth"] == 0]
        rest = [n for n in nodes if n not in kept]
        room = max(0, MAX_TREE_NODES - len(kept))
        more = len(rest) - room
        keep_set = {id(n) for n in kept + rest[:room]}
        nodes = [n for n in nodes if id(n) in keep_set]
    recycled = [{"path": (os.path.relpath(p, root) if root and _norm(p).startswith(_norm(root) + os.sep) else p)
                 .replace(os.sep, "/"), "kind": kind} for p, kind in diff["recycled"]]
    return {"root": root or "", "nodes": nodes, "recycled": recycled, "more": more}


# ── comparing with the preview ──────────────────────────────────────────
def _same_place(a: Optional[str], b: Optional[str]) -> bool:
    if not (isinstance(a, str) and isinstance(b, str)):
        return False
    a, b = os.path.normpath(a), os.path.normpath(b)
    return (os.path.normcase(os.path.dirname(a)) == os.path.normcase(os.path.dirname(b))
            and os.path.basename(a) == os.path.basename(b))


def compare(row: Dict[str, Any], actual: Dict[str, Any]) -> Optional[str]:
    """None if the real handler did what the card predicted, else why not
    (a plain sentence)."""
    c = row.get("change") or {}
    k = c.get("kind")
    n = row.get("n")
    err = actual.get("error")
    expect_fail = k == "recycle" and not c.get("eligible")
    if err and not expect_fail:
        return f"Step {n} failed in the rehearsal: {err}"
    if expect_fail:
        return None if err else f"Step {n}: the preview said it can't be recycled, but the rehearsal recycled it."
    if k == "recycle":
        return None
    want = c.get("path")
    got = actual.get("path")
    if not _same_place(want, got):
        # names in quotes: a trailing dot or space is often the whole difference
        same_dir = _norm(os.path.dirname(str(got))) == _norm(os.path.dirname(str(want)))
        g, w = (os.path.basename(str(got)), os.path.basename(str(want))) if same_dir else (got, want)
        return f'Step {n} ended at "{g}" in the rehearsal; the preview said "{w}".'
    if k == "move" and bool(c.get("source_kept")) != bool(actual.get("source_kept")):
        return (f"Step {n}: the rehearsal kept the original after copying it to the other drive; the preview "
                "said it would go to the Recycle Bin." if actual.get("source_kept") else
                f"Step {n}: the rehearsal recycled the original; the preview said it would be kept.")
    return None


# ── running it ──────────────────────────────────────────────────────────
def on_disk(path: str) -> str:
    """The name the item really has on disk (Windows strips trailing dots
    and spaces, and keeps an existing item's case), found by its file ID."""
    try:
        st = os.lstat(path)
        folder = os.path.dirname(os.path.abspath(path))
        for e in os.scandir(folder):
            if e.inode() == st.st_ino:
                return os.path.join(folder, e.name)
    except OSError:
        pass
    return path


def _remap(shadow: Shadow, args: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(args)
    for k in PATH_ARGUMENTS:
        v = out.get(k)
        if isinstance(v, str) and v.strip():
            raw = v.strip().strip('"')
            if os.path.isabs(raw) and ntpath.splitdrive(raw)[0][1:2] == ":":
                out[k] = shadow.to_shadow(raw)
    return out


def _numbers(ns: List[int]) -> str:
    from app.card_view import _numbers as fmt
    return fmt(ns)


def rehearse(rows: List[Dict[str, Any]], step_args: Dict[int, Dict[str, Any]], task_id: str,
             mode: Optional[str] = None, time_cap: Optional[float] = None,
             on_shadow=None) -> Dict[str, Any]:
    """Rehearses the card rows' file steps on a shadow and returns the
    result for the card (it goes into the card's hashed arguments). Never
    raises; the shadow is always removed (try/finally). `on_shadow(shadow,
    builder)` (tests only) looks at the shadow just before it is removed."""
    start = time.monotonic()
    mode = mode if mode in MODES else current_mode()
    want, why = wanted(rows, mode)
    base = {"version": 1, "mode": mode, "why": why, "status": "", "rehearsed": 0, "of": 0, "steps": [],
            "mismatch": [], "click_only": False, "cap": None, "tree": None, "changes": {}, "entries": 0,
            "copied_bytes": 0, "stubs": 0, "elapsed_ms": 0}
    file_ns = [r.get("n") for r in rows if _file_row(r)]
    base["of"] = len(file_ns)
    if not want:
        base["status"] = "nothing" if why == "no file steps" else ("off" if mode == "never" else "not_needed")
        return base
    shadow = None
    try:
        from app import file_ops
        _k32()
        cap_s = TIME_CAP_SECONDS if time_cap is None else time_cap
        deadline = start + cap_s
        needs = plan_needs(rows, step_args)
        shadow = Shadow(task_id)
        b = _Builder(shadow, deadline, set())
        limit = len(rows)            # rows[:limit] can be rehearsed
        stop_why = ""
        cap = None
        for i, (row, nd) in enumerate(zip(rows, needs)):
            if row.get("tool") in FILE_TOOLS_NOT_REHEARSED and row.get("decision") in ("asks", "runs"):
                limit, stop_why = i, "an earlier step can't be rehearsed (restore from the Recycle Bin)"
                break
            if not _file_row(row):
                continue
            if row.get("decided_after"):
                limit, stop_why = i, f"decided after step {row['decided_after']} (it reads untrusted content)"
                break
            if nd["skip"]:
                limit, stop_why = i, nd["skip"]
                break
            b.bytes_wanted |= {_norm(p) for p in nd["bytes"]}       # this step's bytes, from here on
            try:
                for p in sorted(nd["bytes"]):
                    b.item(p)                                        # (upgrades a stub made for an earlier step)
                for d in sorted(nd["listings"]):
                    b.listing(d)
                for d in sorted(nd["whole"]):
                    b.whole(d)
                for p in sorted(nd["items"]):
                    b.item(p)
            except CapHit as e:
                limit, stop_why, cap = i, f"stopped at {e}", e.cap
                break
            if {_norm(p) for p in nd["bytes"]} & b.placeholders:
                limit, stop_why = i, "it needs the bytes of a cloud placeholder file, which would download it"
                break
        before = _snapshot(shadow.vol)
        steps, mismatch = [], []
        rehearsed = 0
        failed_at = None
        token = file_ops._SANDBOX.set(shadow)
        try:
            for i, row in enumerate(rows):
                n = row.get("n")
                tool = row.get("tool")
                if row.get("decision") == "refused":
                    steps.append({"n": n, "status": "refused", "why": "refused; it won't run"})
                    continue
                if tool not in REHEARSABLE and tool not in FILE_TOOLS_NOT_REHEARSED:
                    steps.append({"n": n, "status": "previewed_only",
                                  "why": "previewed only (windows, devices and settings have no shadow)"})
                    continue
                if failed_at is not None:
                    steps.append({"n": n, "status": "not_reached", "why": f"not reached (step {failed_at} failed)"})
                    continue
                if i >= limit:
                    status = "previewed_only" if (cap is None and i == limit and "previewed only" in stop_why) \
                        else "not_rehearsed"
                    steps.append({"n": n, "status": status, "why": stop_why or "not rehearsed"})
                    continue
                if time.monotonic() > deadline:
                    limit, stop_why, cap = i, f"stopped at the {cap_s:g} s time cap", "time"
                    steps.append({"n": n, "status": "not_rehearsed", "why": stop_why})
                    continue
                handler = file_ops.REHEARSAL_HANDLERS[tool]
                actual: Dict[str, Any] = {}
                try:
                    out = handler(_remap(shadow, step_args.get(n) or {}))
                    got = out.get("path") if isinstance(out.get("path"), str) else None
                    if got and tool != "recycle_file":
                        got = on_disk(got)            # what's really there, not what the handler meant
                    actual = {"path": shadow.real_path(got) if got else None,
                              "source_kept": bool(out.get("source_kept"))}
                except file_ops.FileOpError as e:
                    actual = {"error": str(e).replace(shadow.vol, "").strip()}
                except OSError as e:
                    actual = {"error": f"{e.strerror or type(e).__name__}"}
                rehearsed += 1
                if nd_space := needs[i].get("no_space"):
                    actual = {"error": nd_space}
                diff_text = compare(row, actual)
                entry = {"n": n, "status": "mismatch" if diff_text else "match", "why": diff_text or ""}
                if actual.get("path"):
                    entry["actual"] = actual["path"]
                if actual.get("error"):
                    entry["error"] = actual["error"][:300]
                steps.append(entry)
                if diff_text:
                    mismatch.append(n)
                if actual.get("error"):
                    failed_at = n           # a failed step ends a real plan too: what follows isn't reached
        finally:
            file_ops._SANDBOX.reset(token)
        after = _snapshot(shadow.vol)
        binned = _snapshot(shadow.bin)
        diff = tree_diff(shadow, before, after, binned)
        focus = [p for nd in needs for p in nd["listings"]]
        tree = build_tree(shadow, after, diff, b.listed, focus)
        partial = rehearsed < len(file_ns) and (cap is not None or failed_at is None)
        if on_shadow is not None:
            on_shadow(shadow, b)
        base.update({
            "status": "partial" if partial else "done", "rehearsed": rehearsed, "steps": steps,
            "mismatch": mismatch, "cap": cap, "stopped": stop_why,
            "click_only": bool(mismatch) or cap is not None,
            "tree": tree, "changes": {k: len(v) for k, v in diff.items() if k not in ("gone", "added_all")},
            "gone": [p for p in diff["gone"]][:20], "entries": b.entries, "copied_bytes": b.copied,
            "stubs": b.stubs, "copies": b.copies, "clones": b.clones,
        })
        return base
    except Unavailable as e:
        base.update({"status": "unavailable", "why": str(e), "click_only": True})
        return base
    except Exception as e:           # a rehearsal that breaks fails closed: click only, and says so
        base.update({"status": "failed", "why": f"{type(e).__name__}: {e}"[:300], "click_only": True})
        return base
    finally:
        if shadow is not None:
            try:
                _remove_tree(shadow.root)
            except Exception:
                pass
        base["elapsed_ms"] = int((time.monotonic() - start) * 1000)


def current_mode() -> str:
    try:
        from app import app_settings
        return app_settings.get_rehearse_mode()
    except Exception:
        return "automatic"


# ── the card's text ─────────────────────────────────────────────────────
MARK_TEXT = {"added": "new", "moved": "moved here", "renamed": "renamed", "recycled": "recycled"}


def view(result: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Plain sentences and the folded tree for the card's Result panel."""
    if not isinstance(result, dict) or not result.get("status") or result.get("status") == "nothing":
        return None
    st = result["status"]
    steps = [s for s in result.get("steps") or [] if isinstance(s, dict)]
    n, m = int(result.get("rehearsed") or 0), int(result.get("of") or 0)
    mism = [s for s in steps if s.get("status") == "mismatch"]
    later = [s["n"] for s in steps if s.get("status") in ("not_rehearsed", "not_reached")]
    previewed = [s["n"] for s in steps if s.get("status") == "previewed_only"]
    lines: List[str] = []
    if st == "off":
        status = "Not rehearsed (turned off in Settings)."
    elif st == "not_needed":
        status = f"Not rehearsed (Automatic: {result.get('why')})."
    elif st == "unavailable":
        status = f"Not rehearsed: {result.get('why')}. This needs a click."
    elif st == "failed":
        status = f"The rehearsal couldn't finish ({result.get('why')}), so this needs a click."
    elif n == m:
        status = (f"Rehearsed all {m} file step{'s' if m != 1 else ''} on a shadow copy"
                  + ("; the result matches the preview." if not mism else "."))
    else:
        status = f"Rehearsed {n} of {m} file steps" + (f" ({result.get('stopped')})" if result.get("stopped") else "") + "."
        if result.get("cap"):
            status += " The rest wasn't rehearsed, so this needs a click."
    if later:
        lines.append(f"Not rehearsed: {_numbers(later)}.")
    if previewed:
        lines.append(f"Previewed only: {_numbers(previewed)}.")
    banner = ""
    if mism:
        banner = (f"The rehearsal disagrees with the preview on {_numbers([s['n'] for s in mism])}. You can still "
                  "approve, but only one step at a time.")
    ch = result.get("changes") or {}
    summary = ", ".join(f"{v} {k}" for k, v in (("added", ch.get("added")), ("moved", ch.get("moved")),
                                                 ("renamed", ch.get("renamed")), ("recycled", ch.get("recycled")))
                        if v)
    tree = result.get("tree") or {}
    nodes = []
    for node in tree.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        nodes.append({"path": str(node.get("path", "")), "name": str(node.get("name", "")),
                      "depth": int(node.get("depth") or 0), "kind": "dir" if node.get("kind") == "dir" else "file",
                      "files": int(node.get("files") or 0) if node.get("kind") == "dir" else None,
                      "listed": bool(node.get("listed", True)),
                      "mark": node.get("mark") or "", "mark_text": MARK_TEXT.get(node.get("mark") or "", ""),
                      "from": str(node.get("from") or "")})
    return {"title": "Result", "status": status, "banner": banner, "mismatches": [s.get("why", "") for s in mism][:20],
            "lines": lines, "summary": summary, "root": str(tree.get("root") or ""), "nodes": nodes,
            "recycled": [str(r.get("path", "")) for r in tree.get("recycled") or [] if isinstance(r, dict)][:100],
            "more": int(tree.get("more") or 0), "step_by_step": bool(mism),
            "click_only_reason": ("Click only, because the rehearsal disagreed with the preview." if mism else
                                  "Click only, because not every step could be rehearsed."
                                  if result.get("click_only") else "")}
