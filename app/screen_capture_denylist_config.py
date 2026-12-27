"""
Read-only loader for ARK's CONFIGURABLE screen-capture process denylist
(config/screen_capture_denylist.json) -- the human-editable second
layer under app.screen_qa's hard, non-configurable floor
(_HARD_DENIED_SCREEN_CAPTURE_PROCESSES in that module: real Windows
credential-prompt processes like consent.exe/LogonUI.exe, which this
config file can never remove). This file exists so an operator can add
their OWN password manager, banking app, or anything else they never
want captured, without editing Python.

Same "no agent-reachable writer" principle as every other *_config.py
loader in this codebase (launchable_apps_config.py,
input_target_apps_config.py, watched_dirs_config.py,
browser_allowed_domains_config.py): no write function exists here or
anywhere else -- only a human editing config/screen_capture_denylist.json
directly can change this list.

A missing file, malformed JSON, or a missing/malformed
'denied_process_images' list all degrade to the small, shipped default
list below (NOT to an empty list) -- the safe failure direction for a
denylist is to keep denying what it already denied, not to silently
drop protection because a config file became unreadable.
"""

import json
import os

CONFIG_PATH = os.path.abspath("./config/screen_capture_denylist.json")

# Used only if the config file is missing or unreadable -- real software
# a human is likely to actually have installed, so a corrupted config
# degrades to "still protects the common case," not "protects nothing."
_FALLBACK_DEFAULTS = [
    "keepass.exe", "keepassxc.exe", "1password.exe",
    "bitwarden.exe", "lastpass.exe", "dashlane.exe",
]


def load_screen_capture_denylist() -> list:
    """Loads config/screen_capture_denylist.json's 'denied_process_images' list, lowercased and stripped."""
    if not os.path.exists(CONFIG_PATH):
        return list(_FALLBACK_DEFAULTS)

    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(f"[screen_capture_denylist_config] Failed to read '{CONFIG_PATH}', using fallback defaults: {e}")
        return list(_FALLBACK_DEFAULTS)

    entries = data.get("denied_process_images") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        print(f"[screen_capture_denylist_config] '{CONFIG_PATH}' has no valid 'denied_process_images' list, using fallback defaults.")
        return list(_FALLBACK_DEFAULTS)

    valid = []
    for entry in entries:
        if not isinstance(entry, str) or not entry.strip():
            print(f"[screen_capture_denylist_config] Skipping malformed denylist entry: {entry!r}")
            continue
        valid.append(entry.strip().lower())

    return valid
