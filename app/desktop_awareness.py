"""
Read-only Windows desktop awareness: lists currently open, visible,
titled top-level windows and the real application (process) each belongs
to, via pywin32's raw Win32 API -- already a real, committed project
dependency (see requirements.txt's pywin32==312 pin), no new dependency
added for this.

Deliberately, structurally read-only. The only Win32 calls anywhere in
this file are pure reads: EnumWindows, GetWindowText, IsWindowVisible,
GetWindowThreadProcessId, OpenProcess (with the minimal
PROCESS_QUERY_LIMITED_INFORMATION access right -- not even
PROCESS_QUERY_INFORMATION, let alone anything that could act on the
process), GetModuleFileNameEx, and CloseHandle. This file does not
import or reference SetForegroundWindow, PostMessage, SendMessage,
keybd_event, SendInput, mouse_event, ShowWindow, DestroyWindow,
CloseWindow, PostQuitMessage, pywinauto, or any UI Automation surface --
not merely unused, genuinely absent, verified by a real static scan in
tests/test_desktop_awareness_no_act_capability.py, not just this
docstring's promise. Clicking, typing, focusing, or closing a window is a
structurally separate, later capability this module does not create any
path toward.

Isolated from the rest of ARK, same as audio_mode.py: nothing here is
imported by retriever.py, doc_mode.py, evaluator.py, or knowledge_graph.py.
"""

import os

import win32api
import win32con
import win32gui
import win32process


def list_open_applications() -> dict:
    """
    Enumerates currently visible, titled top-level windows (EnumWindows,
    not EnumChildWindows -- top-level application windows only, the same
    scope Alt-Tab/taskbar-style enumeration uses) and resolves each to
    its real owning process.

    Returns:
        {"windows": [{"title": str, "process_name": str, "pid": int}, ...],
         "count": int}

    Never raises. A window whose owning process can't be resolved (a
    protected or elevated process -- real and expected on a real desktop)
    degrades that one entry's process_name to "<unresolvable>" rather
    than dropping the window or failing the whole call.
    """
    windows = []

    def _enum_handler(hwnd, _extra):
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = win32gui.GetWindowText(hwnd)
        if not title.strip():
            return

        _, pid = win32process.GetWindowThreadProcessId(hwnd)

        process_name = "<unresolvable>"
        handle = None
        try:
            handle = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            exe_path = win32process.GetModuleFileNameEx(handle, 0)
            process_name = os.path.basename(exe_path)
        except Exception:
            pass
        finally:
            if handle is not None:
                win32api.CloseHandle(handle)

        windows.append({"title": title, "process_name": process_name, "pid": pid})

    win32gui.EnumWindows(_enum_handler, None)

    return {"windows": windows, "count": len(windows)}
