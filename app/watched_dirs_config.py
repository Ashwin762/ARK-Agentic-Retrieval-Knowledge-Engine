"""
Read-only loader for ARK's watched-directory configuration
(config/watched_dirs.json) -- the folders a human has explicitly approved
for ARK's discovery-style tools to search filenames in: "watched_directories"
for discover_and_answer (document content), and the parallel
"watched_audio_directories" for discover_and_answer_audio (audio content).
These are two separate, independently human-curated lists in the same
config file, not one shared list -- approving a folder of PDFs for document
discovery is not the same decision as approving it for audio discovery, and
conflating the two would let a discovery tool silently start scanning a
directory nobody approved for that content type specifically.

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


def _load_entries(config_key: str) -> list:
    """
    Shared loading/validation logic behind both load_watched_dirs() and
    load_watched_audio_dirs(): reads CONFIG_PATH, pulls the list at
    `config_key`, and returns {"path": str, "label": str, "added_at": str}
    dicts for entries whose path is a real, currently-existing directory
    on this machine.

    Entries whose path no longer exists (e.g. a folder was moved or
    deleted since it was added to the config) are skipped and logged,
    never raised -- a stale entry must not crash any tool that depends on
    this loader. A missing config file, a malformed entry, or a missing/
    invalid list at `config_key` all behave the same as an empty watch
    list, also without raising.
    """
    if not os.path.exists(CONFIG_PATH):
        return []

    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(f"[watched_dirs_config] Failed to read '{CONFIG_PATH}', treating '{config_key}' as empty: {e}")
        return []

    entries = data.get(config_key) if isinstance(data, dict) else None
    if not isinstance(entries, list):
        print(f"[watched_dirs_config] '{CONFIG_PATH}' has no valid '{config_key}' list, ignoring.")
        return []

    valid = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) or not entry["path"].strip():
            print(f"[watched_dirs_config] Skipping malformed '{config_key}' entry: {entry!r}")
            continue

        resolved_path = os.path.abspath(entry["path"])
        if not os.path.isdir(resolved_path):
            print(f"[watched_dirs_config] Skipping '{config_key}' directory that no longer exists: '{resolved_path}'")
            continue

        valid.append({
            "path": resolved_path,
            "label": entry.get("label", ""),
            "added_at": entry.get("added_at", ""),
        })

    return valid


def load_watched_dirs() -> list:
    """
    Loads config/watched_dirs.json's "watched_directories" list -- the
    folders approved for discover_and_answer to search DOCUMENT filenames
    in. See _load_entries() for the real validation/failure behavior.
    """
    return _load_entries("watched_directories")


def load_watched_audio_dirs() -> list:
    """
    Loads config/watched_dirs.json's "watched_audio_directories" list --
    the folders approved for discover_and_answer_audio to search AUDIO
    filenames in. A separate key from "watched_directories" (see this
    module's own docstring for why); same file, same validation behavior
    via _load_entries().
    """
    return _load_entries("watched_audio_directories")
