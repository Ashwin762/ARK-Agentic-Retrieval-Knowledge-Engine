"""
Pause and Stop for a running task, plus what the live panel shows.

Display and control only: Stop and Pause can only make a run do LESS (stop
before the next step, or wait); nothing here can start, approve or widen
anything. The runtime checks stop_requested() before every plan step, and
laptop research checks it between every file, page and web request, so a
Stop takes effect within a second.

The live record is real events only, written by the code doing the work at
the moment it does it ("Reading Survey.pdf, page 4"); nothing is invented
or delayed.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional

_lock = threading.Lock()
_stop: Dict[str, float] = {}
_pause: Dict[str, bool] = {}
_live: Dict[str, Dict[str, Any]] = {}
_local = threading.local()
MAX_DONE = 60


class Stopped(Exception):
    """Raised inside a run when the user pressed Stop."""


def set_current(task_id: Any) -> None:
    _local.task_id = str(task_id) if task_id else None


def current() -> Optional[str]:
    return getattr(_local, "task_id", None)


def request_stop(task_id: str) -> None:
    with _lock:
        _stop[str(task_id)] = time.time()
        _pause.pop(str(task_id), None)


def set_paused(task_id: str, paused: bool) -> None:
    with _lock:
        if paused:
            _pause[str(task_id)] = True
        else:
            _pause.pop(str(task_id), None)
    note(task_id, paused=paused)


def stop_requested(task_id: Optional[str]) -> bool:
    if not task_id:
        return False
    with _lock:
        return str(task_id) in _stop


def paused(task_id: Optional[str]) -> bool:
    with _lock:
        return bool(task_id) and str(task_id) in _pause


def checkpoint(task_id: Optional[str]) -> None:
    """Waits while paused; raises Stopped if Stop was pressed."""
    while True:
        if stop_requested(task_id):
            raise Stopped()
        if not paused(task_id):
            return
        time.sleep(0.1)


def clear(task_id: str) -> None:
    with _lock:
        _stop.pop(str(task_id), None)
        _pause.pop(str(task_id), None)


# ── the live record ───────────────────────────────────────────────────────
def start_live(task_id: str, request: str, kind: str) -> None:
    with _lock:
        if len(_live) > 40:
            for k in sorted(_live, key=lambda k: _live[k].get("started", 0))[:20]:
                _live.pop(k, None)
        _live[str(task_id)] = {"request": request[:300], "kind": kind, "started": time.time(), "action": "",
                               "done": [], "counts": {}, "show": [], "finished": False, "paused": False}


def note(task_id: Optional[str], **fields) -> None:
    if not task_id:
        return
    with _lock:
        rec = _live.get(str(task_id))
        if rec is not None:
            rec.update(fields)


def action(task_id: Optional[str], text: str) -> None:
    """The current action, in plain words, as it starts."""
    note(task_id, action=text[:160])


def done(task_id: Optional[str], text: str) -> None:
    """A finished step."""
    if not task_id:
        return
    with _lock:
        rec = _live.get(str(task_id))
        if rec is not None:
            rec["done"] = (rec["done"] + [{"text": text[:200], "at": time.time()}])[-MAX_DONE:]


def show(task_id: Optional[str], item: Dict[str, Any]) -> None:
    """Something the window should open now (a real source, by number)."""
    if not task_id:
        return
    with _lock:
        rec = _live.get(str(task_id))
        if rec is not None:
            rec["show"] = rec["show"] + [dict(item, at=time.time())]


def finish(task_id: Optional[str], ok: bool = True) -> None:
    note(task_id, finished=True, ok=ok, action="", ended=time.time())


def live(task_id: str) -> Optional[Dict[str, Any]]:
    with _lock:
        rec = _live.get(str(task_id))
        if rec is None:
            return None
        out = dict(rec)
        out["done"] = list(rec["done"])
        out["show"] = list(rec["show"])
        out["paused"] = str(task_id) in _pause
        out["stopping"] = str(task_id) in _stop
        out["elapsed"] = round((rec.get("ended") or time.time()) - rec["started"], 1)
        return out


def wait_if_paused(task_id: Optional[str]) -> bool:
    """Waits while paused. False when Stop was pressed (before or during the pause)."""
    try:
        checkpoint(task_id)
        return True
    except Stopped:
        return False
