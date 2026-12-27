"""Demo folders for live screenshot runs, with no account name in the path.

The B1/B2 screenshots used %TEMP% (C:\\Users\\<name>\\AppData\\Local\\Temp\\...),
so the card's subtitle showed the Windows account name. Live runs now make
their folders here instead:

    C:\\ARK-shots\\<prefix>-<random>      (override with ARK_SHOT_ROOT)

`make()` refuses a root whose path contains the account name or a
\\Users\\ folder, and `remove()` refuses anything outside the root.
"""

import os
import shutil
import stat
import tempfile

DEFAULT_ROOT = "C:\\ARK-shots"


def _account() -> str:
    return (os.environ.get("USERNAME") or os.environ.get("USER") or "").strip()


def shows_account(path: str) -> bool:
    """True if `path` would show the account name or a user-profile folder."""
    p = os.path.normcase(os.path.abspath(path))
    user = _account().lower()
    return bool(user and user in p.lower()) or "\\users\\" in p.lower()


def root() -> str:
    r = os.path.abspath(os.environ.get("ARK_SHOT_ROOT") or DEFAULT_ROOT)
    if shows_account(r):
        raise ValueError("ARK_SHOT_ROOT would show the account name in screenshots; pick a folder like C:\\ARK-shots")
    return r


def make(prefix: str) -> str:
    """A new, empty demo folder under the screenshot root."""
    r = root()
    os.makedirs(r, exist_ok=True)
    path = tempfile.mkdtemp(prefix=f"{prefix}-", dir=r)
    assert not shows_account(path)
    return path


def remove(path: str) -> None:
    """Removes a demo folder made by make(); refuses anything else."""
    r = os.path.normcase(root())
    p = os.path.normcase(os.path.abspath(path))
    if not p.startswith(r + os.sep):
        raise ValueError(f"refusing to remove {path}: not under the screenshot root")

    def writable(func, target, _exc):
        os.chmod(target, stat.S_IWRITE)
        func(target)
    shutil.rmtree(path, onexc=writable)
    try:
        os.rmdir(r)                       # the root too, once it's empty
    except OSError:
        pass
