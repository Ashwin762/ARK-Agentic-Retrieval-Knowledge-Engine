"""
Startup stage timing (P1.5). One process-wide stopwatch started by the
launcher; every stage calls mark("name") and gets a "[startup] name +1.23 s"
line in logs/ark.log (and on the console when there is one). summary()
returns {stage: seconds since launch} for the startup report and tests.
"""

import logging
import threading
import time
from typing import Callable, Dict, Optional

log = logging.getLogger("ark.startup")


class StartupTimer:
    def __init__(self, clock: Callable[[], float] = time.perf_counter):
        self.clock = clock
        self.t0 = clock()
        self._marks: Dict[str, float] = {}
        self._lock = threading.Lock()

    def reset(self) -> None:
        with self._lock:
            self.t0 = self.clock()
            self._marks.clear()

    def mark(self, stage: str, seconds: Optional[float] = None) -> float:
        """Records `stage` at now (or at an explicit seconds-since-launch)."""
        elapsed = round(self.clock() - self.t0 if seconds is None else seconds, 2)
        with self._lock:
            self._marks.setdefault(stage, elapsed)
        log.info("[startup] %s +%.2f s", stage, elapsed)
        print(f"[startup] {stage} +{elapsed:.2f} s", flush=True)
        return elapsed

    def summary(self) -> Dict[str, float]:
        with self._lock:
            return dict(self._marks)


def seconds_since_process_start() -> float:
    """How long ago Windows created this process (GetProcessTimes), so the
    startup report includes interpreter boot and early imports, not just
    what happens after the launcher's timer starts. 0.0 if unavailable."""
    try:
        import ctypes
        from ctypes import wintypes

        class FILETIME(ctypes.Structure):
            _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.DWORD)]

        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        # Explicit argtypes: the pseudo-handle is 0xFFFF...FFFF, which ctypes
        # can't pass as a default int on 64-bit Windows.
        kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(FILETIME)] * 4
        kernel32.GetSystemTimeAsFileTime.argtypes = [ctypes.POINTER(FILETIME)]
        created, exited, kernel, user, now = FILETIME(), FILETIME(), FILETIME(), FILETIME(), FILETIME()
        if not kernel32.GetProcessTimes(kernel32.GetCurrentProcess(), ctypes.byref(created), ctypes.byref(exited),
                                        ctypes.byref(kernel), ctypes.byref(user)):
            return 0.0
        kernel32.GetSystemTimeAsFileTime(ctypes.byref(now))
        to_int = lambda ft: (ft.hi << 32) | ft.lo  # noqa: E731
        return max(0.0, (to_int(now) - to_int(created)) / 1e7)
    except Exception:
        return 0.0


TIMER = StartupTimer()
