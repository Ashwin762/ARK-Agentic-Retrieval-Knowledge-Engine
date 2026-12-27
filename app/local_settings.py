"""
Phase 5 item 2: the Settings screen's only write path for ARK's opt-in
capability flags.

This module is read by nothing in the agent/tool execution path (see
tests/test_local_settings_unreachable.py) -- it exists purely for a
human-driven HTTP endpoint (api/main.py's /api/v1/settings/flags),
reachable only through a loopback+token-checked FastAPI dependency, never
through a tool definition, LLM output, voice transcript, or approval.

Flags saved here take effect only after a process restart:
apply_saved_settings_to_environment() must be called exactly once, at API
startup, BEFORE register_default_tools() -- changing
config/local_settings.json while ARK is already running has no effect on
the live process, by design (the UI must say "restart required").
"""

import json
import os
from typing import Dict

SETTINGS_PATH = os.path.join("config", "local_settings.json")

# The only flags this module will ever read or write. Any other env var
# name is rejected by save_settings() -- this registry IS the allowlist.
TOGGLEABLE_FLAGS: Dict[str, str] = {
    "ARK_ALLOW_DESKTOP_INPUT": "Desktop UI input (click, type, open apps on this machine)",
    "ARK_ALLOW_BROWSER": "Browser automation",
    "ARK_ALLOW_CLIPBOARD_READ": "Read the system clipboard",
    "ARK_ALLOW_CLIPBOARD_WRITE": "Write the system clipboard",
    "ARK_ALLOW_SCREEN_READ": "Read screen contents (screenshots / OCR)",
    "ARK_ALLOW_GOOGLE": "Google Calendar and Gmail, read-only",
    "ARK_ALLOW_FULL_DISK_ACCESS": "Read files anywhere on disk (not just watched folders)",
}

_TRUTHY = {"1", "true", "yes"}


def _is_env_truthy(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in _TRUTHY


def load_raw_settings() -> Dict[str, bool]:
    """Returns the raw {flag: bool} saved on disk. A missing file, an
    unreadable/corrupt file, or an unrecognised key all resolve to "not
    saved" rather than raising -- flags stay off by default no matter
    what state this file is in."""
    if not os.path.exists(SETTINGS_PATH):
        return {}
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}
    flags = data.get("flags", {})
    if not isinstance(flags, dict):
        return {}
    return {k: bool(v) for k, v in flags.items() if k in TOGGLEABLE_FLAGS}


def apply_saved_settings_to_environment() -> None:
    """
    Call exactly ONCE, at process startup, before register_default_tools().

    For each saved flag that is True, sets the corresponding env var to
    "1" -- but only if that env var is not already explicitly present in
    the real environment, so an operator's real environment always wins
    over a saved UI preference. Never clears or unsets a flag that is
    off; it simply does not set it, matching the existing unset-means-off
    convention every ARK_ALLOW_* flag already uses.
    """
    saved = load_raw_settings()
    for flag_name, enabled in saved.items():
        if enabled and flag_name not in os.environ:
            os.environ[flag_name] = "1"


def get_effective_flags() -> Dict[str, Dict]:
    """Per-flag status for the Settings screen: whether it is active
    right now in this running process, whether it is saved on disk for
    the next restart, and whether those two disagree."""
    saved = load_raw_settings()
    result = {}
    for flag_name, description in TOGGLEABLE_FLAGS.items():
        active = _is_env_truthy(flag_name)
        is_saved = saved.get(flag_name, False)
        result[flag_name] = {
            "description": description,
            "active": active,
            "saved": is_saved,
            "restart_required": active != is_saved,
        }
    return result


def get_allowlists() -> Dict[str, object]:
    """Read-only snapshot of the existing allowlist config files, for
    display on the Settings screen alongside the flags. Never writes to
    any of these -- they keep their own existing loaders elsewhere."""
    allowlist_files = {
        "launchable_apps": os.path.join("config", "launchable_apps.json"),
        "watched_dirs": os.path.join("config", "watched_dirs.json"),
        "screen_capture_denylist": os.path.join("config", "screen_capture_denylist.json"),
        "browser_allowed_domains": os.path.join("config", "browser_allowed_domains.json"),
        "input_target_apps": os.path.join("config", "input_target_apps.json"),
    }
    out: Dict[str, object] = {}
    for key, path in allowlist_files.items():
        if not os.path.exists(path):
            out[key] = None
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                out[key] = json.load(f)
        except (json.JSONDecodeError, OSError):
            out[key] = None
    return out


def save_settings(flags: Dict[str, bool]) -> Dict[str, bool]:
    """
    The one write path for these flags. Validates every key against
    TOGGLEABLE_FLAGS (raises ValueError on an unknown key -- it will
    never silently accept an arbitrary env var name), merges onto
    whatever is already saved, and writes {"flags": {...}} to
    SETTINGS_PATH. Never touches os.environ itself: a saved change only
    takes effect once the process restarts and
    apply_saved_settings_to_environment() runs again.
    """
    unknown = set(flags) - set(TOGGLEABLE_FLAGS)
    if unknown:
        raise ValueError(f"Unknown settings flag(s): {sorted(unknown)}")
    current = load_raw_settings()
    current.update({k: bool(v) for k, v in flags.items()})
    os.makedirs(os.path.dirname(SETTINGS_PATH) or ".", exist_ok=True)
    with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump({"flags": current}, f, indent=2)
    return current
