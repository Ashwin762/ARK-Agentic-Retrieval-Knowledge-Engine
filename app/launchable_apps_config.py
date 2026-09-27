"""
Read-only loader for ARK's launchable-application allowlist
(config/launchable_apps.json) -- the closed set of specific applications
a human has explicitly approved for the launch_application tool to ever
start, one exact real path per entry, keyed by a short `id` the tool's
input schema accepts INSTEAD OF a path (see app.launch_app's own
docstring for why the tool never accepts a raw path or filename from the
planner).

By design, this module contains no write/save function, and no write
function to this config exists anywhere else in the codebase either --
same principle as app.watched_dirs_config.py. Only a human editing
config/launchable_apps.json directly can ever change which applications
may be launched.

This allowlist is NOT the only gate: app.desktop_launch_safety.py
provides a SECOND, independent, non-configurable check beneath it -- a
small hard-coded denylist of dangerous executable identities (shells,
script hosts, living-off-the-land binaries) that is refused even if a
human mistakenly adds one to this config. See that module's own
docstring for why this file's own validation alone is not enough.
"""

import json
import os

CONFIG_PATH = os.path.abspath("./config/launchable_apps.json")


def load_launchable_apps() -> list:
    """
    Loads config/launchable_apps.json and returns a list of
    {"id": str, "label": str, "path": str, "added_at": str} dicts -- one
    per entry whose path is a real, currently-existing FILE on this
    machine (not a directory -- an app must resolve to one specific
    executable, never a folder to search).

    Entries whose path no longer exists, or whose `id` is missing/blank/
    duplicated, are skipped and logged, never raised -- a stale or
    malformed entry must not crash the tool that depends on this loader.
    A missing or malformed config file behaves the same as an empty
    allowlist, also without raising.

    Deliberately does NOT check the hard-coded dangerous-executable
    denylist here -- that is app.desktop_launch_safety's own, separate
    responsibility, checked independently at launch time so it stays a
    genuinely independent second gate rather than folded into this
    config-loading step.
    """
    if not os.path.exists(CONFIG_PATH):
        return []

    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(f"[launchable_apps_config] Failed to read '{CONFIG_PATH}', treating as no launchable apps: {e}")
        return []

    entries = data.get("launchable_apps") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        print(f"[launchable_apps_config] '{CONFIG_PATH}' has no valid 'launchable_apps' list, ignoring.")
        return []

    valid = []
    seen_ids = set()
    for entry in entries:
        if not isinstance(entry, dict):
            print(f"[launchable_apps_config] Skipping malformed launchable-app entry: {entry!r}")
            continue

        app_id = entry.get("id")
        if not isinstance(app_id, str) or not app_id.strip():
            print(f"[launchable_apps_config] Skipping launchable-app entry with missing/blank 'id': {entry!r}")
            continue
        if app_id in seen_ids:
            print(f"[launchable_apps_config] Skipping duplicate launchable-app id '{app_id}' (first one wins).")
            continue

        raw_path = entry.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            print(f"[launchable_apps_config] Skipping launchable-app '{app_id}' with missing/blank 'path'.")
            continue

        resolved_path = os.path.abspath(raw_path)
        if not os.path.isfile(resolved_path):
            print(f"[launchable_apps_config] Skipping launchable-app '{app_id}': path is not a real file: '{resolved_path}'")
            continue

        seen_ids.add(app_id)
        valid.append({
            "id": app_id,
            "label": entry.get("label", app_id),
            "path": resolved_path,
            "added_at": entry.get("added_at", ""),
        })

    return valid


def get_launchable_app(app_id: str) -> dict:
    """
    Returns the single {"id", "label", "path", "added_at"} entry matching
    `app_id` from the current allowlist, or None if no currently-valid
    entry matches. This -- not a raw path -- is what app.launch_app's
    handler looks up from the tool's `app_id` argument; there is no code
    path from a planner-supplied string to a real filesystem path that
    skips this lookup.
    """
    for entry in load_launchable_apps():
        if entry["id"] == app_id:
            return entry
    return None
