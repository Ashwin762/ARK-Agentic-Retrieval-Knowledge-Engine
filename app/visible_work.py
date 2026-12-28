"""
Visible work for research: File Explorer opened with the real source file
selected, and afterwards closed again -- only the window ARK opened.

How "only ARK's window" is made sure: the Explorer windows that exist are
listed BEFORE ARK opens one; the new window is the one that appears after,
showing the source's folder. Closing re-checks the same window handle is
still an Explorer window at that folder, and never touches any window that
was there before (the user's own). Read-only: nothing is moved or changed.
"""

from __future__ import annotations

import os
import subprocess
import time
from typing import Callable, Dict, List, Optional, Set


def _shell_windows() -> Dict[int, str]:
    """{hwnd: folder path} for every open File Explorer window."""
    out: Dict[int, str] = {}
    try:
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        shell = win32com.client.Dispatch("Shell.Application")
        for w in shell.Windows():
            try:
                hwnd = int(w.HWND)
                folder = w.Document.Folder.Self.Path
            except Exception:
                continue
            out[hwnd] = folder or ""
    except Exception:
        pass
    return out


class ExplorerOpener:
    def __init__(self, list_windows: Callable[[], Dict[int, str]] = _shell_windows,
                 launch: Optional[Callable[[str], None]] = None,
                 close_window: Optional[Callable[[int], None]] = None,
                 is_explorer: Optional[Callable[[int], bool]] = None):
        self.list_windows = list_windows
        self.launch = launch or self._launch
        self.close_window = close_window or self._close
        self.is_explorer = is_explorer or self._is_explorer
        self.opened: List[Dict] = []
        self._before: Set[int] = set()

    @staticmethod
    def _launch(path: str) -> None:
        subprocess.Popen(["explorer.exe", "/select,", os.path.normpath(path)],
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    @staticmethod
    def _close(hwnd: int) -> None:
        import win32con
        import win32gui
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)

    @staticmethod
    def _is_explorer(hwnd: int) -> bool:
        try:
            import win32gui
            return win32gui.IsWindow(hwnd) and win32gui.GetClassName(hwnd) in ("CabinetWClass", "ExploreWClass")
        except Exception:
            return False

    def select(self, path: str, wait: float = 4.0) -> Optional[int]:
        """Opens Explorer at the file's folder with the file selected. Returns
        the new window's handle, or None if no new window could be identified
        (then nothing will be closed later)."""
        folder = os.path.normcase(os.path.dirname(os.path.abspath(path)))
        self._before = set(self.list_windows())
        self.launch(path)
        deadline = time.time() + wait
        while time.time() < deadline:
            now = self.list_windows()
            new = [h for h, f in now.items() if h not in self._before
                   and os.path.normcase(os.path.abspath(f or "")) == folder]
            if new:
                self.opened.append({"hwnd": new[0], "folder": folder})
                return new[0]
            time.sleep(0.15)
        return None

    def close_opened(self) -> int:
        """Closes only the windows this opener opened (re-checked). Returns how many."""
        closed = 0
        now = self.list_windows()
        for w in self.opened:
            h = w["hwnd"]
            if h in self._before:
                continue                      # never a window that was there before
            if h not in now or os.path.normcase(os.path.abspath(now[h] or "")) != w["folder"]:
                continue                      # moved elsewhere or gone: leave it alone
            if not self.is_explorer(h):
                continue
            self.close_window(h)
            closed += 1
        self.opened = []
        return closed
