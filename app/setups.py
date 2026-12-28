"""Personalised setups (demo review, Part 4): named groups like "Study" or
"Presentation" -- apps to open, where their windows go, volume, brightness.

What a setup is (and isn't):
  * Made only in Settings (the loopback Settings API writes it through
    app.app_settings.save_setups, which the agent / tool path never imports).
    Nothing the model, a tool, a file or a voice command says can create or
    change one.
  * Triggered only by its name in the user's own words ("Study", "start
    study", "study mode"), matched here in code -- never by the model, and
    never from text that came from a file, a web page, a tool's output or a
    routine (agent_runtime checks _user_words before calling match()).
  * Run as an ordinary plan made of existing tools (launch_known_application,
    snap_window, set_system_volume, set_screen_brightness): the normal plan
    card with preview, per-step approvals, ledger and rewind, under the
    normal approval rules. No new capability.
  * Checked strictly every time it is read: an unknown field, an app outside
    the known-app list, a bad position or level, a duplicate or reserved
    name -- that setup is rejected (and the reason reported), never guessed.

This module only reads settings.json.
"""

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

SETTINGS_KEY = "setups"
SETUP_FIELDS = frozenset({"name", "apps", "layout", "volume", "brightness"})
LAYOUT_FIELDS = frozenset({"app", "position"})
POSITIONS = ("left", "right", "top_left", "top_right", "bottom_left", "bottom_right", "maximize", "center")
MAX_SETUPS = 10
MAX_APPS = 6
_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 ]{0,29}$")
# Names that are (or start) ARK's own commands.
_RESERVED = frozenset({"rewind", "undo", "redo", "stop", "cancel", "yes", "no", "approve", "deny", "help",
                       "delete", "settings", "setup", "setups", "mode"})
_TRIGGER_VERBS = ("start", "run", "use", "begin", "load", "switch to", "set up", "open", "go to")
_TRIGGER_SUFFIXES = ("", " mode", " setup")
TOOLS = ("launch_known_application", "snap_window", "set_system_volume", "set_screen_brightness")


class SetupError(ValueError):
    pass


def settings_path() -> Path:
    override = os.getenv("ARK_SETTINGS_FILE")
    return Path(override) if override else Path.home() / ".ark" / "settings.json"


def _norm(text: str) -> str:
    t = re.sub(r"[^a-z0-9 ]+", " ", str(text or "").lower())
    return " ".join(t.split())


def _is_level(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 100


def validate_setup(obj: Any, known_ids: Iterable[str]) -> Dict[str, Any]:
    """One setup, exactly as stored, or SetupError with the reason."""
    known = set(known_ids)
    if not isinstance(obj, dict):
        raise SetupError("a setup must be an object")
    extra = sorted(set(obj) - SETUP_FIELDS)
    if extra:
        raise SetupError(f"unknown field(s): {', '.join(map(str, extra))}")
    name = obj.get("name")
    if not isinstance(name, str) or not _NAME_RE.match(name) or name != " ".join(name.split()):
        raise SetupError("the name must be 1-30 letters, digits or spaces, starting with a letter")
    if _norm(name) in _RESERVED or _norm(name).split()[0] in _RESERVED:
        raise SetupError(f"'{name}' is one of ARK's own commands")
    try:
        from app.local_intents import match_local_intent
        if match_local_intent(name) is not None:
            raise SetupError(f"'{name}' already means something to ARK")
    except SetupError:
        raise
    except Exception:
        pass
    apps = obj.get("apps", [])
    if not isinstance(apps, list) or len(apps) > MAX_APPS or not all(isinstance(a, str) for a in apps):
        raise SetupError(f"apps must be a list of at most {MAX_APPS} app ids")
    if len(set(apps)) != len(apps):
        raise SetupError("an app is listed twice")
    unknown = [a for a in apps if a not in known]
    if unknown:
        raise SetupError(f"not in the known-app list: {', '.join(unknown)}")
    layout = obj.get("layout", [])
    if not isinstance(layout, list) or len(layout) > MAX_APPS:
        raise SetupError("layout must be a list")
    seen = set()
    for row in layout:
        if not isinstance(row, dict) or set(row) != LAYOUT_FIELDS:
            raise SetupError("each layout entry needs exactly 'app' and 'position'")
        if row["app"] not in apps:
            raise SetupError(f"layout names {row['app']!r}, which the setup doesn't open")
        if row["position"] not in POSITIONS:
            raise SetupError(f"unknown window position {row['position']!r}")
        if row["app"] in seen:
            raise SetupError(f"{row['app']} is placed twice")
        seen.add(row["app"])
    for key in ("volume", "brightness"):
        if key in obj and obj[key] is not None and not _is_level(obj[key]):
            raise SetupError(f"{key} must be a whole number from 0 to 100")
    if not apps and obj.get("volume") is None and obj.get("brightness") is None:
        raise SetupError("a setup must open an app or set the volume or brightness")
    return {"name": name, "apps": list(apps), "layout": [dict(r) for r in layout],
            "volume": obj.get("volume"), "brightness": obj.get("brightness")}


def validate_all(items: Any, known_ids: Iterable[str]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """(valid setups, problems). Each invalid setup is rejected on its own."""
    known = list(known_ids)
    if items is None:
        return [], []
    if not isinstance(items, list):
        return [], ["setups must be a list"]
    out, problems, names = [], [], set()
    for i, obj in enumerate(items[:MAX_SETUPS * 2]):
        label = obj.get("name") if isinstance(obj, dict) and isinstance(obj.get("name"), str) else f"#{i + 1}"
        try:
            s = validate_setup(obj, known)
        except SetupError as e:
            problems.append(f"setup {label!r} rejected: {e}")
            continue
        key = _norm(s["name"])
        if key in names:
            problems.append(f"setup {label!r} rejected: the name is used twice")
            continue
        if len(out) >= MAX_SETUPS:
            problems.append(f"setup {label!r} rejected: at most {MAX_SETUPS} setups")
            continue
        names.add(key)
        out.append(s)
    return out, problems


def known_app_ids() -> List[str]:
    try:
        from app.known_apps_config import load_known_apps
        return [a["id"] for a in load_known_apps()]
    except Exception:
        return []


def load_setups() -> Tuple[List[Dict[str, Any]], List[str]]:
    """The stored setups, checked strictly (read-only)."""
    try:
        data = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], []
    if not isinstance(data, dict):
        return [], ["settings.json isn't an object"]
    return validate_all(data.get(SETTINGS_KEY), known_app_ids())


def match(text: str, setups: Optional[List[Dict[str, Any]]] = None) -> Optional[Dict[str, Any]]:
    """The setup the user's whole request names, or None. Whole-utterance only:
    "Study", "study mode", "start study", "switch to study setup"."""
    t = _norm(text)
    if not t:
        return None
    if setups is None:
        setups = load_setups()[0]
    for s in setups:
        n = _norm(s["name"])
        forms = {n + suf for suf in _TRIGGER_SUFFIXES}
        forms |= {f"{v} {f}" for v in _TRIGGER_VERBS for f in list(forms)}
        forms |= {f"{f} please" for f in list(forms)}
        if t in forms:
            return s
    return None


def steps_for(setup: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The setup as ordinary tool steps: open the apps, place their windows,
    then the levels. Each step goes through the normal plan card and approvals."""
    from app.known_apps_config import get_known_app
    from app.preview import window_image
    steps = []
    for app_id in setup.get("apps") or []:
        app = get_known_app(app_id)
        label = (app or {}).get("label") or app_id
        steps.append({"tool": "launch_known_application", "arguments": {"app_id": app_id},
                      "description": f"Open {label}"})
    for row in setup.get("layout") or []:
        app = get_known_app(row["app"])
        if app is None:
            continue
        steps.append({"tool": "snap_window", "arguments": {"process_image": window_image(app),
                                                           "position": row["position"]},
                      "description": f"Put {app.get('label') or row['app']} {row['position'].replace('_', ' ')}"})
    if setup.get("volume") is not None:
        steps.append({"tool": "set_system_volume", "arguments": {"percent": setup["volume"]},
                      "description": f"Set the volume to {setup['volume']}%"})
    if setup.get("brightness") is not None:
        steps.append({"tool": "set_screen_brightness", "arguments": {"percent": setup["brightness"]},
                      "description": f"Set the brightness to {setup['brightness']}%"})
    return steps
