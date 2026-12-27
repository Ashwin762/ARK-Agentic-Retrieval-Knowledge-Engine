"""
Who announces due reminders (P2): exactly one owner at a time.

When the tray assistant runs it is the only alert owner: it renews a short
lease here every few seconds and toasts + speaks + acknowledges reminders.
The web console and the Electron window ask GET .../reminders/owner and,
while the assistant holds the lease, only *show* due reminders in a list:
no toast, no notification, no acknowledgement. If the assistant quits it
releases the lease at once; if it dies, the lease simply expires
(LEASE_SECONDS) and the console takes over again -- the hand-off works in
both directions without any process having to clean up after another.

In-memory only (the backend is one process). No secrets.
"""

import threading
import time
from typing import Callable, Optional

LEASE_SECONDS = 15.0
KNOWN_OWNERS = frozenset({"assistant"})


class AlertOwner:
    def __init__(self, clock: Callable[[], float] = time.monotonic, lease_seconds: float = LEASE_SECONDS):
        self.clock = clock
        self.lease_seconds = lease_seconds
        self._lock = threading.Lock()
        self._owner: Optional[str] = None
        self._expires = 0.0

    def claim(self, owner: str) -> dict:
        if owner not in KNOWN_OWNERS:
            raise ValueError(f"unknown alert owner {owner!r}")
        with self._lock:
            self._owner, self._expires = owner, self.clock() + self.lease_seconds
        return self.state()

    def release(self, owner: str) -> dict:
        with self._lock:
            if self._owner == owner:
                self._owner, self._expires = None, 0.0
        return self.state()

    def current(self) -> Optional[str]:
        with self._lock:
            if self._owner is not None and self.clock() >= self._expires:
                self._owner = None
            return self._owner

    def state(self) -> dict:
        owner = self.current()
        return {"owner": owner, "console_should_alert": owner is None}


ALERT_OWNER = AlertOwner()
