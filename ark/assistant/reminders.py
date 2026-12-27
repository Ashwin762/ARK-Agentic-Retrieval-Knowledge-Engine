"""
Timer / reminder alerts for the tray assistant (M13).

Polls the backend's existing GET /api/v1/agent/reminders/due (the same
endpoint the Electron shell and the web console use), and for each newly
due reminder: shows a Windows toast via the tray, speaks it once no voice
turn is running, then acknowledges it so it stops being due everywhere.
Reminders are created only through the create_timer / create_reminder
tools (ASK); this module only reads and acknowledges them.
"""

import threading
from typing import Callable, Optional


def alert_text(reminder: dict) -> str:
    text = str(reminder.get("text") or "").strip().rstrip(".")
    if not text:
        return "Your reminder is due."
    if text.lower().startswith("timer"):
        return text + "."  # create_timer text already reads "Timer: 1 minute is up"
    return f"Reminder: {text}."


class ReminderWatcher:
    def __init__(self, client, controller, notify: Callable[[str], None], poll_seconds: float = 5.0,
                 sleep: Optional[Callable[[float], bool]] = None):
        self.client = client
        self.controller = controller
        self.notify = notify
        self.poll_seconds = poll_seconds
        self._stop = threading.Event()
        self._sleep = sleep or self._stop.wait
        self._announced = set()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="ark-reminders", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        release = getattr(self.client, "release_alert_owner", None)
        if release is not None:
            try:
                release()  # the console takes over right away instead of after the lease expires
            except Exception:
                pass

    def _run(self) -> None:
        while not self._stop.is_set():
            self.poll_once()
            if self._sleep(self.poll_seconds):
                break

    def show_notifications(self) -> int:
        """S2: ARK's own notifications (show_notification tool), queued by
        the backend; shown in the tray, not spoken. Never raises."""
        take = getattr(self.client, "take_notifications", None)
        if take is None:
            return 0
        try:
            items = take() or []
        except Exception:
            return 0
        shown = 0
        for item in items:
            text = str((item or {}).get("text") or "")[:220]
            if not text:
                continue
            try:
                self.notify(text)
                shown += 1
            except Exception:
                pass
        return shown

    def poll_once(self) -> int:
        """Renews our alert-owner lease (we're the only one who toasts and
        speaks reminders while running), then announces every newly due
        reminder. Returns how many. Never raises."""
        claim = getattr(self.client, "claim_alert_owner", None)
        if claim is not None:
            try:
                claim()
            except Exception:
                pass  # backend restarting: the lease will be renewed next poll
        self.show_notifications()
        try:
            due = self.client.due_reminders() or []
        except Exception:
            return 0  # backend restarting / offline: try again next poll
        count = 0
        for reminder in due:
            rid = reminder.get("id")
            if not rid or rid in self._announced:
                continue
            self._announced.add(rid)
            text = alert_text(reminder)
            try:
                self.notify(text)
            except Exception:
                pass
            self.controller.announce(text)
            try:
                self.client.acknowledge_reminder(rid)
            except Exception:
                pass
            count += 1
        return count
