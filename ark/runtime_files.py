"""
Runtime files in %USERPROFILE%\\.ark (P1.5). Neither holds secrets.

  assistant.lock  {"pid", "hotkey", "started_at"}   the tray assistant is running
                  (ark.assistant.presence; Electron releases its hotkey)
  backend.json    {"port", "pid", "started_at"}     the launcher's backend
                  (Electron attaches to it instead of starting its own)

A file whose PID is no longer alive is stale: readers ignore it and
remove it. Both files are removed on a clean quit. Overrides for tests:
ARK_ASSISTANT_LOCK, ARK_BACKEND_FILE.
"""

import json
import os
import sys
import time
from pathlib import Path
from typing import Callable, Optional

ARK_DIR = Path.home() / ".ark"


def backend_file_path() -> Path:
    override = os.getenv("ARK_BACKEND_FILE")
    return Path(override) if override else ARK_DIR / "backend.json"


def pid_alive(pid) -> bool:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # access denied: it exists
        try:
            code = wintypes.DWORD()
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def _write_json(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)
    return path


def read_live(path: Path, is_alive: Callable[[int], bool] = pid_alive, cleanup: bool = True) -> Optional[dict]:
    """The file's data if its PID is alive; None (and the file removed) if
    it's stale, unreadable or missing."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        data = None
    if isinstance(data, dict) and is_alive(data.get("pid")):
        return data
    if cleanup:
        try:
            path.unlink()
        except OSError:
            pass
    return None


def write_backend_file(port: int, pid: Optional[int], path: Optional[Path] = None) -> Path:
    return _write_json(path or backend_file_path(),
                       {"port": int(port), "pid": int(pid) if pid else os.getpid(), "started_at": int(time.time())})


def remove_backend_file(path: Optional[Path] = None) -> None:
    try:
        (path or backend_file_path()).unlink()
    except OSError:
        pass


def cleanup_stale(is_alive: Callable[[int], bool] = pid_alive) -> list:
    """Removes stale runtime files at startup. Returns the paths removed."""
    from ark.assistant.presence import lock_path
    removed = []
    for path in (lock_path(), backend_file_path()):
        if path.exists() and read_live(path, is_alive) is None:
            removed.append(path)
    return removed


def stop_running_ark(kill: Optional[Callable[[int], None]] = None,
                     is_alive: Callable[[int], bool] = pid_alive) -> list:
    """Stops the running assistant (and with it, via its job object, the
    backend) plus a backend listed on its own, using the PIDs in our runtime
    files. Returns the PIDs stopped. The files are then stale and removed."""
    from ark.assistant.presence import lock_path
    if kill is None:
        import subprocess

        def kill(pid: int) -> None:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=15)
    stopped = []
    for path in (lock_path(), backend_file_path()):
        data = read_live(path, is_alive, cleanup=False)
        if data and data.get("pid") not in stopped:
            kill(int(data["pid"]))
            stopped.append(int(data["pid"]))
        try:
            path.unlink()
        except OSError:
            pass
    return stopped
