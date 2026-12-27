"""
Read-only loader for the known-app allowlist (config/known_apps.json) used
by launch_known_application -- docs/proposal_app_allowlist.md, Option A.

Separate from config/launchable_apps.json on purpose: apps listed here are
opened by a LOW-risk tool (still ASK, but a spoken "yes" is accepted),
while everything else stays behind launch_application (CRITICAL, click to
approve). Same posture as app.launchable_apps_config: no write function
exists anywhere for this file, each entry resolves to one real executable,
never a folder, and app.desktop_launch_safety's hard denylist is still
checked at launch time, independently of this file.
"""

import json
import os
from typing import Optional

CONFIG_PATH = os.path.abspath("./config/known_apps.json")
_MAX_ENTRIES = 32


def _resolve(paths) -> Optional[str]:
    if isinstance(paths, str):
        paths = [paths]
    if not isinstance(paths, list):
        return None
    for raw in paths:
        if not isinstance(raw, str) or not raw.strip():
            continue
        expanded = os.path.expandvars(raw.strip())
        if "%" in expanded:  # an unset variable -- never guess
            continue
        candidate = os.path.abspath(expanded)
        if os.path.isfile(candidate):
            return candidate
    return None


def load_known_apps(config_path: Optional[str] = None) -> list:
    """Returns [{"id", "label", "path"}] for entries that resolve to an
    existing file. Missing/malformed config -> []. Never raises."""
    path = config_path or CONFIG_PATH
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(f"[known_apps_config] Failed to read '{path}', treating as no known apps: {e}")
        return []
    entries = data.get("known_apps") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return []

    valid, seen = [], set()
    for entry in entries[:_MAX_ENTRIES]:
        if not isinstance(entry, dict):
            continue
        app_id = entry.get("id")
        if not isinstance(app_id, str) or not app_id.strip() or app_id in seen:
            continue
        resolved = _resolve(entry.get("paths", entry.get("path")))
        if resolved is None:
            print(f"[known_apps_config] Skipping known app '{app_id}': no listed path exists on this machine.")
            continue
        seen.add(app_id)
        valid.append({"id": app_id, "label": entry.get("label", app_id), "path": resolved})
    return valid


def get_known_app(app_id: str, config_path: Optional[str] = None) -> Optional[dict]:
    for entry in load_known_apps(config_path):
        if entry["id"] == app_id:
            return entry
    return None
