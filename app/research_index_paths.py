"""Where the laptop research index lives: ARK's local data folder
(~/.ark/research-index, which app.path_safety already keeps away from every
file tool), or ARK_RESEARCH_INDEX_DIR for tests. Never in the repo or logs.
The folder is made readable by the current Windows user only."""

import os
import subprocess


def index_dir() -> str:
    override = os.environ.get("ARK_RESEARCH_INDEX_DIR")
    if override:
        return os.path.abspath(override)
    return os.path.join(os.path.expanduser("~"), ".ark", "research-index")


def db_path() -> str:
    return os.path.join(index_dir(), "index.sqlite3")


def ensure_private_dir() -> str:
    """Creates the folder and limits it to the current user (Windows ACL:
    inheritance off, only this user and SYSTEM). Best effort: never raises."""
    d = index_dir()
    fresh = not os.path.isdir(d)
    os.makedirs(d, exist_ok=True)
    if os.name == "nt" and (fresh or not os.path.isfile(os.path.join(d, ".acl"))):
        user = os.environ.get("USERNAME") or ""
        domain = os.environ.get("USERDOMAIN") or ""
        who = f"{domain}\\{user}" if domain and user else user
        if who:
            try:
                subprocess.run(["icacls", d, "/inheritance:r", "/grant:r", f"{who}:(OI)(CI)F",
                                "/grant:r", "*S-1-5-18:(OI)(CI)F"],
                               capture_output=True, timeout=20, check=False,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                with open(os.path.join(d, ".acl"), "w", encoding="utf-8") as f:
                    f.write("user-only\n")
            except Exception:
                pass
    return d
