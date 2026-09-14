"""
Read-only loader for ARK's watched-directory configuration
(config/watched_dirs.json) -- the list of folders a human has explicitly
approved for the discover_and_answer tool to search filenames in.

By design, this module contains no write/save function, and no write
function to this config exists anywhere else in the codebase either.
Only a human editing config/watched_dirs.json directly (or, later, a
separate settings UI entirely outside the Agent Runtime's own
tool-calling reach) can ever change which directories are watched. This
is a stronger boundary than an ASK-gated approval flow: there is no
writer for any tool or Agent Runtime path to call, gated or not.
"""

import json
import os

CONFIG_PATH = os.path.abspath("./config/watched_dirs.json")


def load_watched_dirs() -> list:
    """
    Loads config/watched_dirs.json and returns a list of
    {"path": str, "label": str, "added_at": str} dicts -- one per entry
    whose path is a real, currently-existing directory on this machine.

    Entries whose path no longer exists (e.g. a folder was moved or
    deleted since it was added to the config) are skipped and logged,
    never raised -- a stale entry must not crash any tool that depends
    on this loader. A missing or malformed config file behaves the same
    as an empty watch list, also without raising.
    """
    if not os.path.exists(CONFIG_PATH):
        return []

    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(f"[watched_dirs_config] Failed to read '{CONFIG_PATH}', treating as no watched directories: {e}")
        return []

    entries = data.get("watched_directories") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        print(f"[watched_dirs_config] '{CONFIG_PATH}' has no valid 'watched_directories' list, ignoring.")
        return []

    valid = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) or not entry["path"].strip():
            print(f"[watched_dirs_config] Skipping malformed watched-directory entry: {entry!r}")
            continue

        resolved_path = os.path.abspath(entry["path"])
        if not os.path.isdir(resolved_path):
            print(f"[watched_dirs_config] Skipping watched directory that no longer exists: '{resolved_path}'")
            continue

        valid.append({
            "path": resolved_path,
            "label": entry.get("label", ""),
            "added_at": entry.get("added_at", ""),
        })

    return valid
