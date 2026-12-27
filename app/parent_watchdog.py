"""
Exit when the process that started us is gone (P1.5).

Child processes started by the Electron shell (app.voice_wake_service)
get ARK_PARENT_PID. If the shell dies without stopping them -- killed from
Task Manager, or `npm run electron` stopped hard -- this watchdog ends the
child within a couple of seconds instead of leaving it holding the mic.
The same job a Windows Job Object does, without needing a native Node
module on the Electron side.
"""

import os
import threading
from typing import Callable, Optional


def start_parent_watchdog(parent_pid: Optional[int] = None, *, is_alive: Optional[Callable[[int], bool]] = None,
                          on_parent_exit: Optional[Callable[[], None]] = None, interval: float = 2.0,
                          stop: Optional[threading.Event] = None) -> Optional[threading.Thread]:
    """Starts the watchdog if a parent PID is given (or ARK_PARENT_PID is set).
    Returns the thread, or None when there is nothing to watch."""
    if parent_pid is None:
        raw = os.getenv("ARK_PARENT_PID", "").strip()
        parent_pid = int(raw) if raw.isdigit() else None
    if not parent_pid:
        return None
    if is_alive is None:
        from ark.runtime_files import pid_alive as is_alive
    on_parent_exit = on_parent_exit or (lambda: os._exit(0))
    stop = stop or threading.Event()

    def watch():
        while not stop.wait(interval):
            if not is_alive(parent_pid):
                on_parent_exit()
                return

    thread = threading.Thread(target=watch, name="ark-parent-watchdog", daemon=True)
    thread.start()
    return thread
