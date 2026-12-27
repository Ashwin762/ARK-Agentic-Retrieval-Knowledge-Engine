"""
Global push-to-talk hotkey via Win32 RegisterHotKey.

RegisterHotKey is exclusive: if another process (for example ARK's own
Electron shell, which also binds Ctrl+Alt+Space) already owns the combo,
registration fails and start() raises HotkeyUnavailableError instead of
silently sharing the key. WM_HOTKEY only reports key-down, so release is
detected by polling GetAsyncKeyState on the trigger key.
"""

import ctypes
import threading
from typing import Callable, Optional, Tuple

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
HOTKEY_ID = 0xA11

_MODIFIERS = {
    "ctrl": MOD_CONTROL, "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN, "super": MOD_WIN,
}
_NAMED_KEYS = {
    "space": 0x20, "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
    "backspace": 0x08, "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
}


class HotkeyUnavailableError(RuntimeError):
    pass


def parse_hotkey(combo: str) -> Tuple[int, int]:
    """'ctrl+alt+space' -> (MOD_CONTROL | MOD_ALT, VK_SPACE). Exactly one non-modifier key."""
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    mods, key = 0, None
    for part in parts:
        if part in _MODIFIERS:
            mods |= _MODIFIERS[part]
        elif key is not None:
            raise ValueError(f"Hotkey '{combo}' has more than one non-modifier key.")
        elif part in _NAMED_KEYS:
            key = _NAMED_KEYS[part]
        elif len(part) == 1 and part.isalnum():
            key = ord(part.upper())
        elif part.startswith("f") and part[1:].isdigit() and 1 <= int(part[1:]) <= 24:
            key = 0x70 + int(part[1:]) - 1
        else:
            raise ValueError(f"Unknown key '{part}' in hotkey '{combo}'.")
    if key is None:
        raise ValueError(f"Hotkey '{combo}' needs a non-modifier key.")
    if mods == 0:
        raise ValueError(f"Hotkey '{combo}' needs at least one modifier (ctrl/alt/shift/win).")
    return mods, key


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", ctypes.c_uint),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
        ("time", ctypes.c_uint32),
        ("pt_x", ctypes.c_long),
        ("pt_y", ctypes.c_long),
    ]


class HotkeyListener:
    """Calls on_press(is_held) on each hotkey press. is_held() reports whether
    the trigger key is still down, so the caller can record until release."""

    def __init__(self, combo: str, on_press: Callable[[Callable[[], bool]], None], user32=None, kernel32=None):
        self.combo = combo
        self.modifiers, self.vk = parse_hotkey(combo)
        self.on_press = on_press
        self._user32 = user32
        self._kernel32 = kernel32
        self._thread: Optional[threading.Thread] = None
        self._thread_id: Optional[int] = None
        self._ready = threading.Event()
        self._error: Optional[str] = None

    def _libs(self):
        if self._user32 is None:
            self._user32 = ctypes.windll.user32
        if self._kernel32 is None:
            self._kernel32 = ctypes.windll.kernel32
        return self._user32, self._kernel32

    def is_held(self) -> bool:
        user32, _ = self._libs()
        return bool(user32.GetAsyncKeyState(self.vk) & 0x8000)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="ark-hotkey", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=5)
        if self._error:
            raise HotkeyUnavailableError(self._error)

    def _run(self) -> None:
        user32, kernel32 = self._libs()
        self._thread_id = kernel32.GetCurrentThreadId()
        if not user32.RegisterHotKey(None, HOTKEY_ID, self.modifiers | MOD_NOREPEAT, self.vk):
            electron_note = (" (ARK's Electron shell binds Ctrl+Alt+Space too)"
                             if (self.modifiers, self.vk) == parse_hotkey("ctrl+alt+space") else "")
            self._error = (
                f"Could not register the hotkey '{self.combo}' -- another app already owns it"
                f"{electron_note}. Close that app, or choose another combo: set \"hotkey\" in "
                f"the assistant config file or the ARK_ASSISTANT_HOTKEY environment variable "
                f"(for example ctrl+alt+a)."
            )
            self._ready.set()
            return
        self._ready.set()
        try:
            msg = _MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                    self.on_press(self.is_held)
        finally:
            user32.UnregisterHotKey(None, HOTKEY_ID)

    def stop(self) -> None:
        if self._thread_id is not None and self._user32 is not None:
            self._user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
