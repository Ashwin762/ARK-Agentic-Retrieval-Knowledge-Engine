"""
take_screenshot (M13): capture the screen once and save it as a PNG inside
a human-approved watched folder -- never anywhere else.

Gates, in order:
  1. Foreground-app denial: the same check ask_about_screen uses
     (app.screen_qa._screen_capture_denial_reason -- credential prompts are
     a hard floor; config/screen_capture_denylist.json adds more). A denied
     foreground app means no capture at all.
  2. Destination: the first (or the label-selected) directory from
     config/watched_dirs.json, subfolder "ARK Screenshots". The final path
     is re-checked with app.path_safety.is_path_hard_denied and must stay
     inside that watched folder. The file name is generated here; nothing
     from the planner becomes part of the path.

The capture itself is app.screen_capture's in-memory GDI capture; this
module is the only place its bytes are written, and only to that path.
"""

import os
from datetime import datetime
from typing import Callable, Optional

SUBFOLDER = "ARK Screenshots"


def _within(child: str, parent: str) -> bool:
    child, parent = os.path.normcase(os.path.abspath(child)), os.path.normcase(os.path.abspath(parent))
    return os.path.commonpath([child, parent]) == parent


def pick_destination(folder_label: Optional[str] = None, watched: Optional[list] = None) -> str:
    """Returns the directory to save into. Raises ValueError if no watched
    folder is configured or the label doesn't match one."""
    if watched is None:
        from app.watched_dirs_config import load_watched_dirs
        watched = load_watched_dirs()
    if not watched:
        raise ValueError("No watched folders are configured (config/watched_dirs.json), so there is nowhere "
                         "approved to save a screenshot.")
    if folder_label:
        for entry in watched:
            if str(entry.get("label", "")).strip().lower() == folder_label.strip().lower():
                return entry["path"]
        labels = ", ".join(str(e.get("label") or e["path"]) for e in watched)
        raise ValueError(f"No watched folder is labelled '{folder_label}'. Watched folders: {labels}.")
    return watched[0]["path"]


def take_screenshot(folder_label: Optional[str] = None, *, capture: Optional[Callable[[], bytes]] = None,
                    denial_reason: Optional[Callable[[], str]] = None, watched: Optional[list] = None,
                    now: Optional[datetime] = None) -> dict:
    if denial_reason is None:
        from app.screen_qa import _screen_capture_denial_reason as denial_reason
    reason = denial_reason()
    if reason:
        raise PermissionError(f"Screenshot refused: {reason}")

    root = pick_destination(folder_label, watched)
    target_dir = os.path.join(root, SUBFOLDER)
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    path = os.path.join(target_dir, f"screenshot-{stamp}.png")

    from app.path_safety import is_path_hard_denied
    denied, why = is_path_hard_denied(path)
    if denied:
        raise PermissionError(f"Screenshot refused: destination is protected ({why}).")
    if not _within(path, root):
        raise PermissionError("Screenshot refused: destination escaped the watched folder.")

    if capture is None:
        from app.screen_capture import capture_screen_png as capture
    png = capture()
    os.makedirs(target_dir, exist_ok=True)
    counter = 1
    while os.path.exists(path):  # same-second double shot: never overwrite
        path = os.path.join(target_dir, f"screenshot-{stamp}-{counter}.png")
        counter += 1
    with open(path, "xb") as f:
        f.write(png)
    return {"path": path, "folder": root, "bytes": len(png),
            "message": f"Screenshot saved to {SUBFOLDER} in your watched folder."}
