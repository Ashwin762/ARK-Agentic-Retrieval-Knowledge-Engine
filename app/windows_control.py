"""
S2: window control (capability desktop.window, behind ARK_ALLOW_WINDOW_CONTROL).

Targets are chosen by PROCESS IDENTITY: the program's image name
("notepad.exe"), optionally narrowed by the window_id that list_windows
returned. A window_id is only accepted if it really belongs to that
program. Titles are never used to pick a target: they're shown by
list_windows for the user's benefit and are untrusted text (the tool taints
the turn, app.taint).

Never touched (floor rule F7, app.desktop_input_safety.
is_window_target_hard_denied): ARK's own windows (by PID and image), Windows
security and sign-in screens, the desktop and the taskbar.

Reversible actions (focus, move, resize, snap, minimise/maximise/restore)
return "_undo": the inverse call (restore_window_placement / focus_window
with the previous state) and what must still be true (same process, still
where ARK left it). The Execution Boundary records it (app.undo_journal).
close_window sends WM_CLOSE (the app can still ask to save) and can't be
undone.

All coordinates are physical pixels: every call runs with per-monitor DPI
awareness on the calling thread only.
"""

import ctypes
import os
from contextlib import contextmanager
from ctypes import wintypes
from typing import Any, Dict, List, Optional, Tuple

from app import undo_journal
from app.desktop_input_safety import is_window_target_hard_denied

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
try:
    dwmapi = ctypes.WinDLL("dwmapi")
except OSError:  # pragma: no cover
    dwmapi = None

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
GW_OWNER = 4
SW_MINIMIZE, SW_MAXIMIZE, SW_RESTORE, SW_SHOWNORMAL = 6, 3, 9, 1
SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE = 0x1, 0x2, 0x4, 0x10
WM_CLOSE = 0x0010
DWMWA_EXTENDED_FRAME_BOUNDS, DWMWA_CLOAKED = 9, 14
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
MONITOR_DEFAULTTONEAREST = 2
SNAP_POSITIONS = ("left", "right", "top_left", "top_right", "bottom_left", "bottom_right", "maximize", "center")
STATES = ("minimized", "maximized", "normal")

user32.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM), wintypes.LPARAM]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetWindow.restype = wintypes.HWND
user32.GetForegroundWindow.restype = wintypes.HWND
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
user32.MonitorFromWindow.restype = wintypes.HANDLE
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
for _name in ("IsWindowVisible", "IsIconic", "IsZoomed", "IsWindow", "SetForegroundWindow", "BringWindowToTop"):
    getattr(user32, _name).argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.c_void_p]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowPlacement.argtypes = [wintypes.HWND, ctypes.c_void_p]
user32.SetWindowPlacement.argtypes = [wintypes.HWND, ctypes.c_void_p]
user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]


class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT), ("showCmd", wintypes.UINT),
                ("ptMinPosition", wintypes.POINT), ("ptMaxPosition", wintypes.POINT),
                ("rcNormalPosition", wintypes.RECT)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD)]


class WindowControlError(Exception):
    pass


@contextmanager
def _physical_pixels():
    """Per-monitor-aware v2 on this thread only (restored afterwards)."""
    fn = getattr(user32, "SetThreadDpiAwarenessContext", None)
    if fn is None:
        yield
        return
    fn.restype = ctypes.c_void_p
    fn.argtypes = [ctypes.c_void_p]
    previous = fn(ctypes.c_void_p(-4))
    try:
        yield
    finally:
        if previous:
            fn(ctypes.c_void_p(previous))


# ── identity ────────────────────────────────────────────────────────────
def _pid_of(hwnd) -> int:
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _image_and_created(pid: int) -> Tuple[str, str]:
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return "", ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        image = buf.value if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)) else ""
        times = [wintypes.FILETIME() for _ in range(4)]
        created = ""
        if kernel32.GetProcessTimes(h, *[ctypes.byref(t) for t in times]):
            created = f"{times[0].dwHighDateTime}:{times[0].dwLowDateTime}"
        return image, created
    finally:
        kernel32.CloseHandle(h)


def _class_of(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _title_of(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def _cloaked(hwnd) -> bool:
    if dwmapi is None:
        return False
    value = wintypes.DWORD(0)
    dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), DWMWA_CLOAKED, ctypes.byref(value), ctypes.sizeof(value))
    return value.value != 0


def _rect(hwnd) -> List[int]:
    r = wintypes.RECT()
    user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r))
    return [r.left, r.top, r.right, r.bottom]


def _state(hwnd) -> str:
    if user32.IsIconic(wintypes.HWND(hwnd)):
        return "minimized"
    if user32.IsZoomed(wintypes.HWND(hwnd)):
        return "maximized"
    return "normal"


def _top_level_windows() -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, GW_OWNER):
            return True
        if user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW or _cloaked(hwnd):
            return True
        title = _title_of(hwnd)
        if not title:
            return True
        pid = _pid_of(hwnd)
        image, created = _image_and_created(pid)
        out.append({"hwnd": int(hwnd), "pid": pid, "image": image, "created": created,
                    "class": _class_of(hwnd), "title": title})
        return True

    user32.EnumWindows(visit, 0)
    return out


def _allowed(w: Dict[str, Any]) -> Tuple[bool, str]:
    denied, reason = is_window_target_hard_denied(w["image"], w["class"], w["pid"])
    return (not denied), reason


def _norm_image(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise WindowControlError("Say which program's window, by its program name (for example notepad.exe).")
    return os.path.basename(value.strip()).lower()


def resolve_target(process_image: str, window_id: Optional[int] = None) -> Dict[str, Any]:
    """The one window of this program to act on. Never chooses by title."""
    image = _norm_image(process_image)
    matches = [w for w in _top_level_windows() if os.path.basename(w["image"]).lower() == image]
    if window_id is not None:
        matches = [w for w in matches if w["hwnd"] == int(window_id)]
        if not matches:
            raise WindowControlError(f"Window {window_id} isn't an open {image} window.")
    if not matches:
        raise WindowControlError(f"There's no open {image} window.")
    allowed = [w for w in matches if _allowed(w)[0]]
    if not allowed:
        raise WindowControlError(_allowed(matches[0])[1])
    if len(allowed) > 1:
        raise WindowControlError(f"{image} has {len(allowed)} windows open; list the windows and say which one "
                                 f"(window_id). Nothing was changed.")
    return allowed[0]


def wait_for_window(process_image: str, seconds: float = 6.0, poll: float = 0.25) -> bool:
    """Read-only: True once a top-level window of this program is open, False
    after `seconds`. Used right after launching a known app, so a following
    "place its window" step finds the window (Windows 11 apps can take a
    second or two to show it)."""
    import time
    image = os.path.basename(str(process_image or "")).lower()
    if not image:
        return False
    end = time.monotonic() + max(0.0, seconds)
    while True:
        try:
            if any(os.path.basename(w["image"]).lower() == image for w in _top_level_windows()):
                return True
        except Exception:
            pass
        if time.monotonic() >= end:
            return False
        time.sleep(poll)


# ── placement and undo ──────────────────────────────────────────────────
def _get_placement(hwnd) -> Dict[str, Any]:
    wp = WINDOWPLACEMENT()
    wp.length = ctypes.sizeof(WINDOWPLACEMENT)
    user32.GetWindowPlacement(wintypes.HWND(hwnd), ctypes.byref(wp))
    r = wp.rcNormalPosition
    return {"flags": wp.flags, "showCmd": wp.showCmd,
            "min": [wp.ptMinPosition.x, wp.ptMinPosition.y], "max": [wp.ptMaxPosition.x, wp.ptMaxPosition.y],
            "normal": [r.left, r.top, r.right, r.bottom], "rect": _rect(hwnd)}


def _set_placement(hwnd, p: Dict[str, Any]) -> None:
    wp = WINDOWPLACEMENT()
    wp.length = ctypes.sizeof(WINDOWPLACEMENT)
    wp.flags = p["flags"]
    wp.showCmd = p["showCmd"]
    wp.ptMinPosition = wintypes.POINT(*p["min"])
    wp.ptMaxPosition = wintypes.POINT(*p["max"])
    wp.rcNormalPosition = wintypes.RECT(*p["normal"])
    if not user32.SetWindowPlacement(wintypes.HWND(hwnd), ctypes.byref(wp)):
        raise WindowControlError("Windows refused to restore that window.")
    if p["showCmd"] == SW_SHOWNORMAL and p.get("rect"):
        # Snapped windows keep their snapped rect outside rcNormalPosition.
        l, t, r, b = p["rect"]
        user32.SetWindowPos(wintypes.HWND(hwnd), None, l, t, r - l, b - t, SWP_NOZORDER | SWP_NOACTIVATE)


def _identity(w: Dict[str, Any]) -> Dict[str, Any]:
    return {"hwnd": w["hwnd"], "pid": w["pid"], "image": os.path.basename(w["image"]).lower(), "created": w["created"]}


def _same_window(ident: Dict[str, Any]) -> bool:
    hwnd = ident["hwnd"]
    if not user32.IsWindow(wintypes.HWND(hwnd)) or _pid_of(hwnd) != ident["pid"]:
        return False
    image, created = _image_and_created(ident["pid"])
    return os.path.basename(image).lower() == ident["image"] and created == ident["created"]


def _close(a: List[int], b: List[int], tol: int = 3) -> bool:
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def _record(tool: str, w: Dict[str, Any], before: Dict[str, Any], summary: str) -> Dict[str, Any]:
    """The "_undo" block for a placement change (recorded by the boundary)."""
    after = _get_placement(w["hwnd"])
    ident = _identity(w)
    return {"summary": summary,
            "inverse": {"tool_name": "restore_window_placement",
                        "arguments": {"process_image": ident["image"], "window_id": ident["hwnd"], "placement": before}},
            "check": {"kind": "window", "window": ident, "after_rect": after["rect"], "after_state": _state(w["hwnd"])}}


def _check_window(check: Dict[str, Any]) -> Optional[str]:
    with _physical_pixels():
        ident = check["window"]
        if not _same_window(ident):
            return f"that {ident['image']} window was closed"
        if _state(ident["hwnd"]) != check["after_state"] or (
                check["after_state"] == "normal" and not _close(_rect(ident["hwnd"]), check["after_rect"])):
            return f"the {ident['image']} window was moved since, so I left it where it is"
        return None


def _check_window_exists(check: Dict[str, Any]) -> Optional[str]:
    with _physical_pixels():
        ident = check.get("window")
        if not ident or not _same_window(ident):
            return "the window that was in front before is gone"
        return None


undo_journal.register_check("window", _check_window)
undo_journal.register_check("window_exists", _check_window_exists)


# ── tool handlers ───────────────────────────────────────────────────────
def list_windows(arguments: Dict[str, Any]) -> Dict[str, Any]:
    with _physical_pixels():
        rows = []
        for w in _top_level_windows():
            if not _allowed(w)[0]:
                continue
            rows.append({"window_id": w["hwnd"], "process_image": os.path.basename(w["image"]).lower(),
                         "pid": w["pid"], "title": w["title"][:120], "state": _state(w["hwnd"]),
                         "rect": _rect(w["hwnd"])})
    return {"windows": rows, "note": "Titles are shown for you to read; ARK picks windows by program, not title."}


def _bring_to_front(hwnd) -> bool:
    hwnd = wintypes.HWND(hwnd)
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    if user32.SetForegroundWindow(hwnd):
        return True
    # Windows only lets the foreground process hand focus over; attach to its
    # input queue for this one call (the documented AttachThreadInput rule).
    fg = user32.GetForegroundWindow()
    fg_thread = user32.GetWindowThreadProcessId(fg, None)
    me = kernel32.GetCurrentThreadId()
    attached = bool(fg_thread) and fg_thread != me and user32.AttachThreadInput(me, fg_thread, True)
    try:
        user32.BringWindowToTop(hwnd)
        ok = bool(user32.SetForegroundWindow(hwnd))
    finally:
        if attached:
            user32.AttachThreadInput(me, fg_thread, False)
    return ok or user32.GetForegroundWindow() == hwnd.value


def focus_window(arguments: Dict[str, Any]) -> Dict[str, Any]:
    with _physical_pixels():
        w = resolve_target(arguments.get("process_image"), arguments.get("window_id"))
        fg = user32.GetForegroundWindow()
        previous = None
        if fg:
            pid = _pid_of(fg)
            image, created = _image_and_created(pid)
            prev = {"hwnd": int(fg), "pid": pid, "image": os.path.basename(image).lower(), "created": created,
                    "class": _class_of(fg)}
            if is_window_target_hard_denied(image, prev["class"], pid)[0] is False:
                previous = {k: prev[k] for k in ("hwnd", "pid", "image", "created")}
        ok = _bring_to_front(w["hwnd"])
    out = {"message": f"Brought the {_identity(w)['image']} window to the front." if ok else
           "Windows didn't let me bring it to the front; it may be flashing in the taskbar.", "focused": ok}
    if ok and previous:
        out["_undo"] = {"summary": f"Brought the {_identity(w)['image']} window to the front",
                        "inverse": {"tool_name": "focus_window",
                                    "arguments": {"process_image": previous["image"], "window_id": previous["hwnd"]}},
                        "check": {"kind": "window_exists", "window": previous}}
    return out


def _int(arguments: Dict[str, Any], name: str, lo: int, hi: int) -> int:
    value = arguments.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WindowControlError(f"{name} must be a number.")
    value = int(value)
    if not lo <= value <= hi:
        raise WindowControlError(f"{name} must be between {lo} and {hi}.")
    return value


def _restore_if_needed(hwnd) -> None:
    if user32.IsIconic(wintypes.HWND(hwnd)) or user32.IsZoomed(wintypes.HWND(hwnd)):
        user32.ShowWindow(wintypes.HWND(hwnd), SW_RESTORE)


def move_window(arguments: Dict[str, Any]) -> Dict[str, Any]:
    with _physical_pixels():
        w = resolve_target(arguments.get("process_image"), arguments.get("window_id"))
        x, y = _int(arguments, "x", -10000, 10000), _int(arguments, "y", -10000, 10000)
        before = _get_placement(w["hwnd"])
        _restore_if_needed(w["hwnd"])
        user32.SetWindowPos(wintypes.HWND(w["hwnd"]), None, x, y, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
        undo = _record("move_window", w, before, f"Moved the {_identity(w)['image']} window")
        return {"message": f"Moved the {_identity(w)['image']} window.", "rect": _rect(w["hwnd"]), "_undo": undo}


def resize_window(arguments: Dict[str, Any]) -> Dict[str, Any]:
    with _physical_pixels():
        w = resolve_target(arguments.get("process_image"), arguments.get("window_id"))
        width, height = _int(arguments, "width", 200, 10000), _int(arguments, "height", 100, 10000)
        before = _get_placement(w["hwnd"])
        _restore_if_needed(w["hwnd"])
        user32.SetWindowPos(wintypes.HWND(w["hwnd"]), None, 0, 0, width, height, SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE)
        undo = _record("resize_window", w, before, f"Resized the {_identity(w)['image']} window")
        return {"message": f"Resized the {_identity(w)['image']} window.", "rect": _rect(w["hwnd"]), "_undo": undo}


def _frame_margins(hwnd) -> Tuple[int, int, int, int]:
    """Windows 10/11 windows have invisible resize borders; snap to the
    visible frame, like Windows' own snap does."""
    if dwmapi is None:
        return 0, 0, 0, 0
    frame = wintypes.RECT()
    if dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(frame),
                                    ctypes.sizeof(frame)) != 0:
        return 0, 0, 0, 0
    l, t, r, b = _rect(hwnd)
    return frame.left - l, frame.top - t, r - frame.right, b - frame.bottom


def _work_area(hwnd) -> Tuple[int, int, int, int]:
    mon = user32.MonitorFromWindow(wintypes.HWND(hwnd), MONITOR_DEFAULTTONEAREST)
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    user32.GetMonitorInfoW(mon, ctypes.byref(mi))
    r = mi.rcWork
    return r.left, r.top, r.right, r.bottom


def snap_window(arguments: Dict[str, Any]) -> Dict[str, Any]:
    position = arguments.get("position")
    if position not in SNAP_POSITIONS:
        raise WindowControlError(f"position must be one of: {', '.join(SNAP_POSITIONS)}.")
    with _physical_pixels():
        w = resolve_target(arguments.get("process_image"), arguments.get("window_id"))
        hwnd = w["hwnd"]
        before = _get_placement(hwnd)
        if position == "maximize":
            user32.ShowWindow(wintypes.HWND(hwnd), SW_MAXIMIZE)
        else:
            _restore_if_needed(hwnd)
            L, T, R, B = _work_area(hwnd)
            W, H = R - L, B - T
            boxes = {
                "left": (L, T, W // 2, H), "right": (L + W // 2, T, W - W // 2, H),
                "top_left": (L, T, W // 2, H // 2), "top_right": (L + W // 2, T, W - W // 2, H // 2),
                "bottom_left": (L, T + H // 2, W // 2, H - H // 2),
                "bottom_right": (L + W // 2, T + H // 2, W - W // 2, H - H // 2),
                "center": (L + W // 6, T + H // 6, W * 2 // 3, H * 2 // 3),
            }
            x, y, cx, cy = boxes[position]
            ml, mt, mr, mb = _frame_margins(hwnd)
            user32.SetWindowPos(wintypes.HWND(hwnd), None, x - ml, y - mt, cx + ml + mr, cy + mt + mb,
                                SWP_NOZORDER | SWP_NOACTIVATE)
        undo = _record("snap_window", w, before, f"Snapped the {_identity(w)['image']} window {position}")
        return {"message": f"Snapped the {_identity(w)['image']} window {position.replace('_', ' ')}.",
                "rect": _rect(hwnd), "_undo": undo}


def set_window_state(arguments: Dict[str, Any]) -> Dict[str, Any]:
    state = arguments.get("state")
    if state not in STATES:
        raise WindowControlError("state must be minimized, maximized or normal.")
    with _physical_pixels():
        w = resolve_target(arguments.get("process_image"), arguments.get("window_id"))
        before = _get_placement(w["hwnd"])
        user32.ShowWindow(wintypes.HWND(w["hwnd"]), {"minimized": SW_MINIMIZE, "maximized": SW_MAXIMIZE,
                                                     "normal": SW_RESTORE}[state])
        undo = _record("set_window_state", w, before, f"Made the {_identity(w)['image']} window {state}")
        return {"message": f"The {_identity(w)['image']} window is {state}.", "_undo": undo}


def _valid_placement(p: Any) -> Dict[str, Any]:
    try:
        out = {"flags": int(p["flags"]), "showCmd": int(p["showCmd"]),
               "min": [int(v) for v in p["min"]][:2], "max": [int(v) for v in p["max"]][:2],
               "normal": [int(v) for v in p["normal"]][:4], "rect": [int(v) for v in p["rect"]][:4]}
    except (KeyError, TypeError, ValueError):
        raise WindowControlError("placement isn't a saved window placement.")
    if out["showCmd"] not in (1, 2, 3, 9) or len(out["normal"]) != 4 or len(out["rect"]) != 4:
        raise WindowControlError("placement isn't a saved window placement.")
    return out


def restore_window_placement(arguments: Dict[str, Any]) -> Dict[str, Any]:
    """Puts a window back to a saved placement (what undo runs)."""
    placement = _valid_placement(arguments.get("placement"))
    with _physical_pixels():
        w = resolve_target(arguments.get("process_image"), arguments.get("window_id"))
        before = _get_placement(w["hwnd"])
        _set_placement(w["hwnd"], placement)
        undo = _record("restore_window_placement", w, before, f"Put the {_identity(w)['image']} window back")
        return {"message": f"Put the {_identity(w)['image']} window back.", "rect": _rect(w["hwnd"]), "_undo": undo}


def close_window(arguments: Dict[str, Any]) -> Dict[str, Any]:
    with _physical_pixels():
        w = resolve_target(arguments.get("process_image"), arguments.get("window_id"))
        # WM_CLOSE, not a kill: the app can still ask to save.
        user32.PostMessageW(wintypes.HWND(w["hwnd"]), WM_CLOSE, 0, 0)
    return {"message": f"Asked the {_identity(w)['image']} window to close. This can't be undone.", "undo_id": None}
