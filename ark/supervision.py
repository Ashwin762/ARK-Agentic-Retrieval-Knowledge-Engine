"""
Crash supervision for the desktop product (P1): restart a failed component
with exponential backoff, at most `max_restarts` times per sliding window
(default 3 per minute), and never fail silently -- every restart and every
give-up is reported through `notify` (tray toast, optionally spoken) and
written to the log.

Used for the backend process (ark.launcher) and the wake-word audio thread
(ark.assistant.wake). Pure logic + one thread; the clock and sleep are
injectable so tests run instantly.
"""

import logging
import threading
import time
from collections import deque
from typing import Callable, Optional

log = logging.getLogger("ark.supervision")


class RestartPolicy:
    """record_failure() returns how long to wait before restarting, or None
    once the restart budget for the current window is used up."""

    def __init__(self, max_restarts: int = 3, window_seconds: float = 60.0, base_delay: float = 1.0,
                 max_delay: float = 8.0, clock: Callable[[], float] = time.monotonic):
        self.max_restarts = max_restarts
        self.window_seconds = window_seconds
        self.base_delay = base_delay
        self.max_delay = max_delay
        self.clock = clock
        self._restarts = deque()

    def _prune(self, now: float) -> None:
        while self._restarts and now - self._restarts[0] >= self.window_seconds:
            self._restarts.popleft()

    def record_failure(self) -> Optional[float]:
        now = self.clock()
        self._prune(now)
        if len(self._restarts) >= self.max_restarts:
            return None
        delay = min(self.max_delay, self.base_delay * (2 ** len(self._restarts)))
        self._restarts.append(now)
        return delay

    @property
    def recent_restarts(self) -> int:
        self._prune(self.clock())
        return len(self._restarts)


class Supervisor:
    """Watches one component. `check()` returns None when healthy or a short
    reason when it has failed; `restart()` brings it back (raising if that
    fails, which counts as another failure)."""

    def __init__(self, name: str, *, check: Callable[[], Optional[str]], restart: Callable[[], None],
                 notify: Callable[[str], None], policy: Optional[RestartPolicy] = None,
                 on_give_up: Optional[Callable[[str], None]] = None, poll_seconds: float = 2.0,
                 sleep: Optional[Callable[[float], bool]] = None):
        self.name = name
        self.check = check
        self.restart = restart
        self.notify = notify
        self.policy = policy or RestartPolicy()
        self.on_give_up = on_give_up
        self.poll_seconds = poll_seconds
        self._stop = threading.Event()
        self._sleep = sleep or self._stop.wait
        self._thread: Optional[threading.Thread] = None
        self.gave_up = False
        self.restarts = 0

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name=f"ark-supervise-{self.name}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def _run(self) -> None:
        while not self._stop.is_set() and not self.gave_up:
            self.step()
            if self._sleep(self.poll_seconds):
                break

    def step(self) -> str:
        """One supervision pass. Returns 'ok', 'restarted' or 'gave_up'."""
        if self.gave_up or self._stop.is_set():
            return "gave_up" if self.gave_up else "ok"
        try:
            reason = self.check()
        except Exception as e:
            reason = f"health check raised {type(e).__name__}: {e}"
        while reason:
            delay = self.policy.record_failure()
            if delay is None:
                return self._give_up(reason)
            message = f"ARK {self.name} stopped ({reason}). Restarting in {delay:.0f} s."
            log.error(message)
            self._safe_notify(message)
            if self._sleep(delay):
                return "ok"  # shutting down
            try:
                self.restart()
                self.restarts += 1
                log.info("ARK %s restarted.", self.name)
                self._safe_notify(f"ARK {self.name} is back.")
                return "restarted"
            except Exception as e:
                reason = f"restart failed: {type(e).__name__}: {e}"
        return "ok"

    def _give_up(self, reason: str) -> str:
        self.gave_up = True
        message = (f"ARK {self.name} keeps failing ({reason}). Gave up after "
                   f"{self.policy.max_restarts} restarts in {self.policy.window_seconds:.0f} s.")
        log.error(message)
        self._safe_notify(message)
        if self.on_give_up:
            try:
                self.on_give_up(message)
            except Exception:
                log.exception("on_give_up handler failed")
        return "gave_up"

    def _safe_notify(self, message: str) -> None:
        try:
            self.notify(message)
        except Exception:
            log.exception("notify failed")
