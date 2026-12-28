"""Windows media session (demo voice, Part 2): play / pause / next through the
system media controls, then read back the real state and track title.

"Playing" is only ever reported after reading the session and seeing
playback_status == Playing. Titles are returned to the caller for the reply on
screen; this module never logs them.
"""

import asyncio
import time
from typing import Any, Dict, Optional

_STATUS = {0: "closed", 1: "opened", 2: "changing", 3: "stopped", 4: "playing", 5: "paused"}


class MediaError(RuntimeError):
    pass


def _manager():
    try:
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as M
    except Exception as e:  # pragma: no cover - Windows-only projection
        raise MediaError("Windows media controls aren't available on this computer.") from e
    return M


async def _session(app: Optional[str]):
    m = await _manager().request_async()
    if app:
        for s in m.get_sessions():
            if app.lower() in str(s.source_app_user_model_id or "").lower():
                return s
        return None
    return m.get_current_session()


async def _read(s) -> Dict[str, Any]:
    info = s.get_playback_info()
    out = {"app": str(s.source_app_user_model_id or ""), "status": _STATUS.get(int(info.playback_status), "unknown"),
           "title": "", "artist": ""}
    try:
        props = await s.try_get_media_properties_async()
        out["title"], out["artist"] = str(props.title or ""), str(props.artist or "")
    except Exception:
        pass
    return out


async def _act(action: str, app: Optional[str], wait_for_session: float, confirm_seconds: float):
    end = time.monotonic() + wait_for_session
    s = await _session(app)
    while s is None and time.monotonic() < end:
        await asyncio.sleep(0.5)
        s = await _session(app)
    if s is None:
        return {"session": False, "status": "none", "title": "", "artist": "", "app": app or ""}
    before = await _read(s)
    if action != "status":
        call = {"play": s.try_play_async, "pause": s.try_pause_async, "next": s.try_skip_next_async}[action]
        await call()
    want = {"play": "playing", "pause": "paused", "next": "playing", "status": None}[action]
    state = await _read(s)
    end = time.monotonic() + confirm_seconds
    while want and time.monotonic() < end:
        if state["status"] == want and (action != "next" or state["title"] != before["title"] or not before["title"]):
            break
        await asyncio.sleep(0.3)
        state = await _read(s)
    state["session"] = True
    state["before"] = before["status"]
    return state


def control(action: str, app: Optional[str] = None, wait_for_session: float = 0.0,
            confirm_seconds: float = 4.0) -> Dict[str, Any]:
    """Does `action` (play | pause | next | status) on the app's media session
    (or the current one) and returns the state read back afterwards."""
    if action not in ("play", "pause", "next", "status"):
        raise MediaError("Say play, pause or next.")
    return asyncio.run(_act(action, app, wait_for_session, confirm_seconds))


def describe(action: str, state: Dict[str, Any], app_label: str = "") -> Dict[str, Any]:
    """The honest reply for a control result: confirmed only when the state read
    back matches what was asked."""
    where = f" in {app_label}" if app_label else ""
    if not state.get("session"):
        return {"confirmed": False, "message": f"Nothing is playing{where}, and there's no player to control. "
                                               "Open Spotify and pick something first."}
    track = state.get("title") or ""
    by = f" by {state['artist']}" if state.get("artist") else ""
    named = f"\u201c{track}\u201d{by}" if track else "music"
    status = state.get("status")
    if action in ("play", "next"):
        if status == "playing":
            verb = "Now playing" if action == "next" else "Playing"
            return {"confirmed": True, "message": f"{verb} {named}{where}."}
        return {"confirmed": False, "message": f"I asked{where} to play, but it isn't playing yet ({status}). "
                                               "Press play in the app."}
    if action == "pause":
        if status == "paused":
            return {"confirmed": True, "message": f"Paused {named}{where}."}
        return {"confirmed": False, "message": f"I asked{where} to pause, but it's still {status}."}
    return {"confirmed": True, "message": f"{named.capitalize()}{where} is {status}."}
