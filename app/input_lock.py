"""
Floor rule F8: while ARK is acting on the user's screen or shell (a
desktop.input, browser.control or system.shell tool is running inside the
Execution Boundary) and for 2 seconds afterwards, the approve endpoints,
grant creation and loosening policy writes are refused with 409. Even if
ARK managed to aim a click at its own Approve button, the backend would
refuse that approval.

State lives in this process only (the backend). The Execution Boundary is
the only caller of hold(); the HTTP endpoints only call active().
"""

import threading
import time
from contextlib import contextmanager

from app.policy_floor import INPUT_LOCK_TAIL_SECONDS

_lock = threading.Lock()
_holders = 0
_released_at = None  # monotonic time of the last release


@contextmanager
def hold():
    global _holders, _released_at
    with _lock:
        _holders += 1
    try:
        yield
    finally:
        with _lock:
            _holders -= 1
            _released_at = time.monotonic()


def active(now=None) -> bool:
    now = time.monotonic() if now is None else now
    with _lock:
        if _holders > 0:
            return True
        return _released_at is not None and (now - _released_at) < INPUT_LOCK_TAIL_SECONDS


MESSAGE = "ARK is acting on your screen right now. Try again in a moment."


def _reset_for_tests() -> None:
    global _holders, _released_at
    with _lock:
        _holders = 0
        _released_at = None
