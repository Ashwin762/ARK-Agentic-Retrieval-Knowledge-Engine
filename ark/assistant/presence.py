"""
"The tray assistant is running" marker for the Electron shell.

While the assistant runs it keeps %USERPROFILE%\\.ark\\assistant.lock (override
with ARK_ASSISTANT_LOCK) containing {"pid", "hotkey", "started_at"}. The
Electron shell (electron/assistantPresence.js) polls it and, while the PID
is alive, releases its own push-to-talk hotkey and pauses its wake word, so
the two never fight over Ctrl+Alt+Space or the mic. The file holds no
secrets and is removed on a clean quit; a stale file (dead PID) is ignored.
"""

import atexit
import json
import os
import time
from pathlib import Path
from typing import Optional


def lock_path() -> Path:
    override = os.getenv("ARK_ASSISTANT_LOCK")
    return Path(override) if override else Path.home() / ".ark" / "assistant.lock"


def write_lock(hotkey: str, path: Optional[Path] = None, pid: Optional[int] = None) -> Path:
    path = path or lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"pid": pid or os.getpid(), "hotkey": hotkey, "started_at": int(time.time())}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)
    atexit.register(remove_lock, path, data["pid"])
    return path


def running_assistant(path: Optional[Path] = None) -> Optional[dict]:
    """The live lock's data, or None. A stale lock (dead PID) is removed."""
    from ark.runtime_files import read_live
    return read_live(path or lock_path())


def remove_lock(path: Optional[Path] = None, pid: Optional[int] = None) -> None:
    """Removes the lock only if it is ours (another assistant may have replaced it)."""
    path = path or lock_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if pid is None or data.get("pid") == pid:
            path.unlink()
    except (OSError, ValueError):
        pass
