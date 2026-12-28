"""
Research scope: which documents on this laptop research may look at.

Read-only rules, checked in code on the resolved real path, the same way at
indexing time and again just before reading:

  * only PDF, DOCX, XLSX, PPTX, TXT, MD and CSV;
  * never Windows, Program Files, ProgramData, AppData, the recycle bin,
    hidden or system folders, .git, node_modules, virtual environments,
    credential and key files, .env files, browser and password data,
    online-only cloud files, ARK's own data, or anything app.path_safety
    hard-denies;
  * never anything the user marked private (app.private_items).

Walking never follows a junction, symlink or shortcut: a link inside the
laptop that points into a private or skipped place is not a way in.
Names only: nothing here opens a file.
"""

from __future__ import annotations

import fnmatch
import os
import stat
import string
from typing import Callable, Dict, Iterable, Iterator, List, Optional, Tuple

DOC_EXTS = {".pdf", ".docx", ".xlsx", ".pptx", ".txt", ".md", ".csv"}

# Folder names skipped anywhere (compared lower-case).
SKIP_DIR_NAMES = {
    "windows", "program files", "program files (x86)", "programdata", "appdata",
    "$recycle.bin", "recycler", "system volume information", "recovery", "perflogs",
    "$windows.~bt", "$windows.~ws", "$winreagent", "msocache", "config.msi", "onedrivetemp",
    ".git", ".hg", ".svn", "node_modules", "__pycache__", "site-packages", "dist-packages",
    "venv", ".venv", "env", ".env", ".tox", ".conda", ".nox", ".mypy_cache", ".pytest_cache",
    ".ssh", ".aws", ".gnupg", ".docker", ".kube", ".azure", ".gcloud", ".ark",
    ".cache", ".npm", ".nuget", ".gradle", ".m2", ".cargo", ".rustup",
    "anaconda3", "miniconda3",
}

# Files whose names say they hold credentials or keys (fnmatch, lower-case).
CREDENTIAL_NAME_PATTERNS = (
    ".env", ".env.*", "*.env", "*.pem", "*.key", "*.pfx", "*.p12", "*.kdbx", "*.kdb", "*.ppk",
    "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", "*.keystore", "*.jks", "*.ovpn",
    "*credential*", "*password*", "*passwd*", "*secret*", "*token*", "wallet*", "*recovery*code*",
    "login data*", "*.gpg", "*.asc",
)

# Windows file attributes (stat.st_file_attributes).
_HIDDEN = 0x2
_SYSTEM = 0x4
_REPARSE = 0x400
_OFFLINE = 0x1000
_RECALL_ON_OPEN = 0x40000
_RECALL_ON_DATA_ACCESS = 0x400000
_ONLINE_ONLY = _OFFLINE | _RECALL_ON_OPEN | _RECALL_ON_DATA_ACCESS

# Reasons shown to the user (counts only).
REASONS = {
    "private": "marked private",
    "online_only": "online-only",
    "credential": "credential or key file",
    "hidden": "hidden or system",
    "too_large": "too large",
    "password": "password protected",
    "scanned": "scanned image (no text)",
    "unreadable": "damaged or unreadable",
    "locked": "in use by another program",
    "too_slow": "took too long to read",
    "duplicate": "duplicate copy",
    "empty": "no text",
}


def norm(path: str) -> str:
    """abspath -> realpath (resolves junctions and symlinks) -> normcase."""
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def fixed_drive_roots() -> List[str]:
    """Every fixed drive (no removable, network, CD or RAM drives)."""
    if os.name != "nt":
        return [os.path.expanduser("~")]
    import ctypes
    roots = []
    kernel = ctypes.windll.kernel32
    for letter in string.ascii_uppercase:
        root = f"{letter}:\\"
        if kernel.GetDriveTypeW(root) == 3:
            roots.append(root)
    return roots


def user_first_folders() -> List[str]:
    """Documents, Desktop and Downloads: their contents are indexed first."""
    home = os.path.expanduser("~")
    out = []
    for name in ("Documents", "Desktop", "Downloads"):
        p = os.path.join(home, name)
        if os.path.isdir(p):
            out.append(p)
    return out


def ark_data_roots() -> List[str]:
    """ARK's own data: never searched (settings, index, activity log)."""
    roots = []
    for var in ("ARK_SETTINGS_FILE", "ARK_ACTIVITY_LOG_PATH", "ARK_UNDO_JOURNAL"):
        v = os.environ.get(var)
        if v:
            roots.append(os.path.dirname(os.path.abspath(v)))
    from app import research_index_paths
    roots.append(research_index_paths.index_dir())
    return roots


def _attrs(st) -> int:
    return int(getattr(st, "st_file_attributes", 0) or 0)


def credential_name(name: str) -> bool:
    low = name.lower()
    return any(fnmatch.fnmatchcase(low, p) for p in CREDENTIAL_NAME_PATTERNS)


class Skipper:
    """The always-skip rules plus path_safety, built once per walk."""

    def __init__(self, extra_roots: Iterable[str] = ()):
        from app import path_safety
        roots = list(path_safety._candidate_hard_denied_roots()) + ark_data_roots() + list(extra_roots)
        self._denied = []
        for r in roots:
            try:
                self._denied.append(norm(r))
            except Exception:
                continue
        home = norm(os.path.expanduser("~"))
        self._appdata = os.path.join(home, "appdata")

    def denied_path(self, resolved: str) -> bool:
        for d in self._denied:
            if resolved == d or resolved.startswith(d + os.sep):
                return True
        return resolved == self._appdata or resolved.startswith(self._appdata + os.sep)

    def dir_reason(self, name: str, resolved: str, st) -> Optional[str]:
        low = name.lower()
        if low in SKIP_DIR_NAMES or low.startswith("$"):
            return "system"
        a = _attrs(st)
        if a & (_HIDDEN | _SYSTEM):
            return "hidden"
        if a & _REPARSE:
            return "link"
        if self.denied_path(resolved):
            return "system"
        return None

    def file_reason(self, name: str, resolved: str, st) -> Optional[str]:
        """None when the file may be indexed; else a REASONS key (or 'type')."""
        ext = os.path.splitext(name)[1].lower()
        if ext not in DOC_EXTS:
            return "type"
        if name.startswith("~$"):
            return "type"                       # Office lock file
        a = _attrs(st)
        if a & _ONLINE_ONLY:
            return "online_only"
        if a & (_HIDDEN | _SYSTEM):
            return "hidden"
        if a & _REPARSE or stat.S_ISLNK(getattr(st, "st_mode", 0)):
            return "link"
        if credential_name(name):
            return "credential"
        if self.denied_path(resolved):
            return "system"
        return None


def is_venv(path: str) -> bool:
    return os.path.isfile(os.path.join(path, "pyvenv.cfg"))


def walk(roots: Iterable[str], private, *, stop: Callable[[], bool] = lambda: False,
         on_dir: Optional[Callable[[str], None]] = None,
         skipper: Optional[Skipper] = None) -> Iterator[Tuple[str, str, object]]:
    """Yields ("doc", path, stat) for every document that may be indexed and
    ("skip", reason, path) for documents that may not (by type: not yielded).
    Never descends into skipped, private or linked folders. Names only."""
    skipper = skipper or Skipper()
    seen = set()
    stack = [r for r in roots]
    while stack:
        if stop():
            return
        top = stack.pop()
        try:
            rtop = norm(top)
        except Exception:
            continue
        if rtop in seen:
            continue
        seen.add(rtop)
        if private.is_private(top):
            continue
        if on_dir:
            on_dir(top)
        try:
            it = os.scandir(top)
        except OSError:
            continue
        subdirs = []
        with it:
            for entry in it:
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                full = entry.path
                if entry.is_dir(follow_symlinks=False):
                    # a reparse point (junction) is reported as a dir; never follow it
                    if skipper.dir_reason(entry.name, os.path.normcase(os.path.abspath(full)), st):
                        continue
                    if private.is_private(full) or is_venv(full):
                        continue
                    subdirs.append(full)
                    continue
                ext = os.path.splitext(entry.name)[1].lower()
                if ext not in DOC_EXTS:
                    continue
                reason = skipper.file_reason(entry.name, os.path.normcase(os.path.abspath(full)), st)
                if reason == "type":
                    continue
                if reason is None and private.is_private(full):
                    reason = "private"
                if reason:
                    if reason != "private":          # private files are never named, not even in skips
                        yield ("skip", reason, full)
                    else:
                        yield ("skip", reason, "")
                    continue
                yield ("doc", full, st)
        stack.extend(sorted(subdirs, reverse=True))


def allowed_to_read(path: str, private, skipper: Optional[Skipper] = None) -> Tuple[bool, str]:
    """The reading-time check: the same rules on the resolved real path, and the
    file must still exist. Fails closed."""
    try:
        resolved = norm(path)
    except Exception:
        return False, "unreadable"
    if private.is_private(path):
        return False, "private"
    skipper = skipper or Skipper()
    if not os.path.isfile(resolved):
        return False, "missing"
    try:
        st = os.stat(resolved)
    except OSError:
        return False, "unreadable"
    reason = skipper.file_reason(os.path.basename(resolved), resolved, st)
    if reason == "link":
        reason = None       # the resolved target itself was checked above
    if reason:
        return False, reason
    # every folder on the way must be allowed too
    reason = ancestor_reason(resolved)
    if reason:
        return False, reason
    return True, ""


def ancestor_reason(resolved: str) -> Optional[str]:
    """Why a folder on the way to `resolved` is not allowed (skipped name,
    hidden or system folder, virtual environment), or None."""
    parent = os.path.dirname(resolved)
    while True:
        name = os.path.basename(parent)
        if not name:
            break
        low = name.lower()
        if low in SKIP_DIR_NAMES or low.startswith("$"):
            return "system"
        try:
            if _attrs(os.stat(parent)) & (_HIDDEN | _SYSTEM):
                return "hidden"
        except OSError:
            return "unreadable"
        if is_venv(parent):
            return "system"
        nxt = os.path.dirname(parent)
        if nxt == parent:
            break
        parent = nxt
    return None
