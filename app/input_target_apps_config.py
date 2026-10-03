"""
Read-only loader for ARK's input-target allowlist
(config/input_target_apps.json) -- the closed set of applications a human
has explicitly approved for the Phase 3 desktop-input tools
(list_window_controls / invoke_ui_element / set_ui_value) to send UI
Automation actions to.

Each entry identifies an app by the PROCESS IMAGE that owns its TARGET
ELEMENTS (e.g. "CalculatorApp.exe"), NOT by top-level window class and
NOT by the top-level window's process. This is a deliberate,
live-verified choice: on Win11, Calculator's top-level window
(ApplicationFrameWindow) is owned by the shared host ApplicationFrameHost.exe
(PID differs from the app), while its actual buttons (num7Button, ...)
are owned by CalculatorApp.exe. Keying on the top-level window process
would be both useless and dangerous -- ApplicationFrameHost.exe hosts
EVERY packaged (UWP) app, so allowlisting it would authorize input into
all of them. Keying on the element-owning image scopes the allowlist to
exactly the one real app.

Separate file and separate loader from launchable_apps_config.py on
purpose: "may ARK LAUNCH this app" and "may ARK send INPUT into this
app's window" are two different human decisions with very different blast
radii, and must not share one list.

By design this module contains NO write/save function, and no write
function to this config exists anywhere else in the codebase either --
same principle as launchable_apps_config.py and watched_dirs_config.py.
Only a human editing config/input_target_apps.json directly can change
which apps may be driven.

This allowlist is NOT the only gate: app.desktop_input_safety.py provides
a SECOND, independent, non-configurable deny floor (shells/terminals,
browsers, settings/registry/privilege surfaces, LOLBins) checked by
process identity, refused even if a human mistakenly allowlists one.
"""

import json
import os

CONFIG_PATH = os.path.abspath("./config/input_target_apps.json")


def load_input_target_apps() -> list:
    """
    Loads config/input_target_apps.json and returns a list of
    {"id": str, "label": str, "process_image": str, "added_at": str}
    dicts -- one per structurally valid entry.

    process_image is normalized to a lowercase basename (e.g.
    "calculatorapp.exe"), since that is how it will be compared against a
    live element's owning-process image and against the deny floor.

    Entries missing/blank id or process_image, or with a duplicate id,
    are skipped and logged, never raised. A missing or malformed config
    file behaves the same as an empty allowlist, also without raising.
    Cannot validate that the process is currently running (it usually
    is not until launched), so only the entry's shape is validated here.
    """
    if not os.path.exists(CONFIG_PATH):
        return []

    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(f"[input_target_apps_config] Failed to read '{CONFIG_PATH}', treating as no input targets: {e}")
        return []

    entries = data.get("input_target_apps") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        print(f"[input_target_apps_config] '{CONFIG_PATH}' has no valid 'input_target_apps' list, ignoring.")
        return []

    valid = []
    seen_ids = set()
    for entry in entries:
        if not isinstance(entry, dict):
            print(f"[input_target_apps_config] Skipping malformed input-target entry: {entry!r}")
            continue
        app_id = entry.get("id")
        if not isinstance(app_id, str) or not app_id.strip():
            print(f"[input_target_apps_config] Skipping input-target entry with missing/blank 'id': {entry!r}")
            continue
        if app_id in seen_ids:
            print(f"[input_target_apps_config] Skipping duplicate input-target id '{app_id}' (first one wins).")
            continue
        image = entry.get("process_image")
        if not isinstance(image, str) or not image.strip():
            print(f"[input_target_apps_config] Skipping input-target '{app_id}' with missing/blank 'process_image'.")
            continue

        seen_ids.add(app_id)
        valid.append({
            "id": app_id,
            "label": entry.get("label", app_id),
            "process_image": os.path.basename(image).strip().lower(),
            "added_at": entry.get("added_at", ""),
        })

    return valid


def get_input_target_app(app_id: str) -> dict:
    """
    Returns the single {"id","label","process_image","added_at"} entry
    matching `app_id`, or None if no currently-valid entry matches. This
    -- not a raw process name -- is what the desktop-input tools look up
    from their `app_id` argument.
    """
    for entry in load_input_target_apps():
        if entry["id"] == app_id:
            return entry
    return None
