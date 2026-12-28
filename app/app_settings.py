"""
The Settings window's store (P2). Replaces hand-editing for:

  ~/.ark/settings.json      LLM provider choice, first-run state (no secrets)
  ~/.ark/assistant.json     hotkey, wake word, voice + rate (ark.assistant.config;
                            the running assistant reloads it within seconds)
  config/watched_dirs.json  watched folders
  config/known_apps.json    apps launch_known_application may open

Like app.local_settings, this module is used ONLY by the loopback Settings
API (api/settings_api.py): nothing in the agent / tool / Execution Boundary
path imports it (tests/test_p2_product.py proves it structurally), so no
LLM output, tool call, voice transcript or approval can write any of these
files. Every write is validated exactly as strictly as the loaders that
read the file back. Keys never pass through here (app.credentials).
Permission policy and risk tiers are not stored anywhere writable: they are
read-only in the UI (policy_view()).
"""

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ARK_DIR = Path.home() / ".ark"
WATCHED_DIRS_PATH = Path("config") / "watched_dirs.json"
KNOWN_APPS_PATH = Path("config") / "known_apps.json"
PROVIDERS = ("groq", "ollama")
MAX_FOLDERS = 20
MAX_APPS = 32

_HOTKEY_RE = re.compile(r"^[a-z0-9+ ]{3,40}$")
_APP_ID_RE = re.compile(r"^[a-z0-9_-]{1,32}$")


class SettingsError(ValueError):
    pass


def settings_path() -> Path:
    override = os.getenv("ARK_SETTINGS_FILE")
    return Path(override) if override else ARK_DIR / "settings.json"


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


# ── app settings (~/.ark/settings.json) ───────────────────────────────
DEFAULT_APP_SETTINGS = {"llm_provider": "groq", "ollama_base_url": "http://localhost:11434", "ollama_model": "",
                        "first_run_complete": False}


def load_app_settings() -> Dict[str, Any]:
    data = _read_json(settings_path(), {})
    out = dict(DEFAULT_APP_SETTINGS)
    if isinstance(data, dict):
        out.update({k: data[k] for k in DEFAULT_APP_SETTINGS if k in data})
    return out


def save_app_settings(changes: Dict[str, Any]) -> Dict[str, Any]:
    current = load_app_settings()
    for key, value in (changes or {}).items():
        if key not in DEFAULT_APP_SETTINGS:
            raise SettingsError(f"Unknown setting '{key}'.")
        if key == "llm_provider":
            if value not in PROVIDERS:
                raise SettingsError(f"llm_provider must be one of {PROVIDERS}.")
        elif key == "ollama_base_url":
            if not isinstance(value, str) or not re.match(r"^http://(127\.0\.0\.1|localhost)(:\d{2,5})?/?$", value):
                raise SettingsError("Ollama must run on this computer (http://localhost:11434).")
        elif key == "ollama_model":
            if not isinstance(value, str) or not re.match(r"^[A-Za-z0-9._:/-]{0,80}$", value):
                raise SettingsError("Invalid Ollama model name.")
        elif key == "first_run_complete":
            value = bool(value)
        current[key] = value
    # Only these keys change; everything else in the file (the research private
    # list, setups, automations, display) is kept.
    path = settings_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):
        raise SettingsError("The settings file can't be read, so it was left as it is.")
    data.update(current)
    _write_json(settings_path(), data)
    apply_app_settings_to_env(current)
    return current


# ── display (theme and snow) ─────────────────────────────────────────────
# Kept in ~/.ark/settings.json under "display". Looks only: nothing reads these
# to decide what ARK may do.
DISPLAY_KEY = "display"
THEMES = ("dark", "black", "navy")
DISPLAY_DEFAULT = {"theme": "dark", "snow": True}


def get_display() -> Dict[str, Any]:
    data = _read_json(settings_path(), {})
    raw = data.get(DISPLAY_KEY) if isinstance(data, dict) else None
    out = dict(DISPLAY_DEFAULT)
    if isinstance(raw, dict):
        if raw.get("theme") in THEMES:
            out["theme"] = raw["theme"]
        if isinstance(raw.get("snow"), bool):
            out["snow"] = raw["snow"]
    return out


def set_display(changes: Any) -> Dict[str, Any]:
    if not isinstance(changes, dict) or set(changes) - set(DISPLAY_DEFAULT):
        raise SettingsError("Display settings are 'theme' and 'snow' only.")
    current = get_display()
    if "theme" in changes:
        if changes["theme"] not in THEMES:
            raise SettingsError(f"theme must be one of {THEMES}.")
        current["theme"] = changes["theme"]
    if "snow" in changes:
        if not isinstance(changes["snow"], bool):
            raise SettingsError("snow must be true or false.")
        current["snow"] = changes["snow"]
    data = _read_json(settings_path(), {})
    data = data if isinstance(data, dict) else {}
    data[DISPLAY_KEY] = current
    _write_json(settings_path(), data)
    return current


# ── undo history retention (R1) ─────────────────────────────────────────
# Kept in ~/.ark/settings.json under its own key, outside DEFAULT_APP_SETTINGS
# (load_app_settings()'s key set is unchanged).
UNDO_RETENTION_KEY = "undo_retention_days"
UNDO_RETENTION_DEFAULT = 14
UNDO_RETENTION_RANGE = (1, 90)


def get_undo_retention_days() -> int:
    data = _read_json(settings_path(), {})
    value = data.get(UNDO_RETENTION_KEY) if isinstance(data, dict) else None
    if isinstance(value, int) and not isinstance(value, bool) and \
            UNDO_RETENTION_RANGE[0] <= value <= UNDO_RETENTION_RANGE[1]:
        return value
    return UNDO_RETENTION_DEFAULT


def set_undo_retention_days(days: Any) -> int:
    if isinstance(days, bool) or not isinstance(days, int) or \
            not UNDO_RETENTION_RANGE[0] <= days <= UNDO_RETENTION_RANGE[1]:
        raise SettingsError("Keep undo history for 1 to 90 days.")
    data = _read_json(settings_path(), {})
    data = data if isinstance(data, dict) else {}
    data[UNDO_RETENTION_KEY] = days
    _write_json(settings_path(), data)
    return days


# ── B3: "Rehearse plans before showing them" ────────────────────────────
# Kept in ~/.ark/settings.json under its own key, like undo retention.
REHEARSE_KEY = "rehearse_plans"
REHEARSE_MODES = ("automatic", "always", "never")
REHEARSE_DEFAULT = "automatic"


def get_rehearse_mode() -> str:
    data = _read_json(settings_path(), {})
    value = data.get(REHEARSE_KEY) if isinstance(data, dict) else None
    return value if value in REHEARSE_MODES else REHEARSE_DEFAULT


def set_rehearse_mode(mode: Any) -> str:
    if mode not in REHEARSE_MODES:
        raise SettingsError("Rehearse plans: choose Automatic, Always or Never.")
    data = _read_json(settings_path(), {})
    data = data if isinstance(data, dict) else {}
    data[REHEARSE_KEY] = mode
    _write_json(settings_path(), data)
    return mode


# ── demo review, Part 4: personalised setups ─────────────────────────────
# Kept in settings.json under "setups". Written only here (the loopback
# Settings API, from ARK's own window); app.setups reads and re-checks them.
def get_setups() -> Dict[str, Any]:
    from app import setups
    valid, problems = setups.load_setups()
    try:
        from app.known_apps_config import load_known_apps
        apps = [{"id": a["id"], "label": a.get("label") or a["id"]} for a in load_known_apps()]
    except Exception:
        apps = [{"id": i, "label": i} for i in setups.known_app_ids()]
    return {"setups": valid, "problems": problems, "positions": list(setups.POSITIONS), "known_apps": apps}


def save_setups(items: Any) -> List[Dict[str, Any]]:
    """Replaces the whole list. Every setup must pass app.setups' strict check;
    one bad setup and nothing is written."""
    from app import setups
    valid, problems = setups.validate_all(items, setups.known_app_ids())
    if problems:
        raise SettingsError("; ".join(problems))
    data = _read_json(settings_path(), {})
    data = data if isinstance(data, dict) else {}
    data[setups.SETTINGS_KEY] = valid
    _write_json(settings_path(), data)
    return valid


def get_sites() -> Dict[str, Any]:
    from app import quick_commands
    return {"sites": quick_commands.load_sites()}


def save_sites(items: Any) -> List[Dict[str, str]]:
    """Demo voice, Part 2: the "open <site>" list. Every entry must be a plain
    https address that passes app.open_url_safety; one bad entry and nothing is
    written."""
    from app import quick_commands
    try:
        valid = quick_commands.check_sites(items)
    except quick_commands.QuickCommandError as e:
        raise SettingsError(str(e))
    data = _read_json(settings_path(), {})
    data = data if isinstance(data, dict) else {}
    data["sites"] = valid
    _write_json(settings_path(), data)
    return valid


def apply_app_settings_to_env(settings: Optional[Dict[str, Any]] = None) -> None:
    """Backend startup and after a save: provider choice into this process's
    environment (app.model_gateway reads it per call). An explicit env var
    set outside ARK still wins at startup."""
    s = settings or load_app_settings()
    os.environ["ARK_MODEL_PROVIDER"] = s["llm_provider"]
    os.environ["ARK_OLLAMA_BASE_URL"] = s["ollama_base_url"]
    if s.get("ollama_model"):
        os.environ["ARK_OLLAMA_MODEL"] = s["ollama_model"]


# ── assistant settings (~/.ark/assistant.json) ────────────────────────
ASSISTANT_EDITABLE = ("hotkey", "wake_word_enabled", "wakeword_model", "wake_threshold", "tts_engine",
                      "tts_voice", "tts_rate", "stt_provider")


def load_assistant_settings() -> Dict[str, Any]:
    from dataclasses import asdict
    from ark.assistant.config import load_config, AssistantConfig
    try:
        cfg = load_config()
    except ValueError:
        cfg = AssistantConfig()
    data = asdict(cfg)
    return {k: data[k] for k in ASSISTANT_EDITABLE}


def save_assistant_settings(changes: Dict[str, Any]) -> Dict[str, Any]:
    from ark.assistant.config import _coerce, default_config_path, ensure_config_file, load_config
    from ark.assistant.hotkey import parse_hotkey
    for key in changes or {}:
        if key not in ASSISTANT_EDITABLE:
            raise SettingsError(f"'{key}' can't be changed here.")
    if "hotkey" in changes:
        hotkey = str(changes["hotkey"]).strip().lower()
        if not _HOTKEY_RE.match(hotkey):
            raise SettingsError("Hotkey must look like ctrl+alt+space.")
        parse_hotkey(hotkey)  # raises ValueError with a clear message
        changes = {**changes, "hotkey": hotkey}
    path = ensure_config_file(default_config_path())
    previous = _read_json(path, {})
    try:
        data = {**previous, **{k: _coerce(k, v) for k, v in changes.items()}}
    except (TypeError, ValueError) as e:
        raise SettingsError(str(e)) from e
    _write_json(path, data)
    try:
        load_config(path)  # full validation (ranges, engine names)
    except ValueError as e:
        _write_json(path, previous)  # roll back: never leave a config the assistant can't load
        raise SettingsError(str(e)) from e
    return load_assistant_settings()


# ── watched folders ───────────────────────────────────────────────────
def load_watched_folders() -> List[Dict[str, str]]:
    data = _read_json(WATCHED_DIRS_PATH, {})
    entries = data.get("watched_directories") if isinstance(data, dict) else None
    return [{"path": e.get("path", ""), "label": e.get("label", "")}
            for e in (entries or []) if isinstance(e, dict)]


def save_watched_folders(folders: List[Dict[str, str]]) -> List[Dict[str, str]]:
    from app.path_safety import is_path_hard_denied
    if not isinstance(folders, list) or len(folders) > MAX_FOLDERS:
        raise SettingsError(f"Up to {MAX_FOLDERS} watched folders.")
    clean = []
    for f in folders:
        path = os.path.abspath(str((f or {}).get("path", "")).strip())
        if not os.path.isdir(path):
            raise SettingsError(f"Folder not found: {path}")
        denied, reason = is_path_hard_denied(path)
        if denied:
            raise SettingsError(f"ARK can't watch {path}: {reason}")
        label = str((f or {}).get("label") or os.path.basename(path) or path)[:80]
        clean.append({"path": path, "label": label, "added_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    data = _read_json(WATCHED_DIRS_PATH, {})
    data = data if isinstance(data, dict) else {}
    data["watched_directories"] = clean
    data.setdefault("watched_audio_directories", [])
    _write_json(WATCHED_DIRS_PATH, data)
    return load_watched_folders()


# ── known apps ────────────────────────────────────────────────────────
def load_known_apps_config() -> List[Dict[str, Any]]:
    data = _read_json(KNOWN_APPS_PATH, {})
    return [a for a in (data.get("known_apps") or []) if isinstance(a, dict)] if isinstance(data, dict) else []


def save_known_apps(apps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    from app.desktop_launch_safety import is_executable_hard_denied
    if not isinstance(apps, list) or len(apps) > MAX_APPS:
        raise SettingsError(f"Up to {MAX_APPS} known apps.")
    clean, seen = [], set()
    for a in apps:
        app_id = str((a or {}).get("id", "")).strip().lower()
        if not _APP_ID_RE.match(app_id) or app_id in seen:
            raise SettingsError(f"Invalid or duplicate app id '{app_id}'.")
        paths = a.get("paths") or ([a["path"]] if a.get("path") else [])
        if not paths or not all(isinstance(p, str) and p.strip() for p in paths):
            raise SettingsError(f"'{app_id}' needs the path to its .exe.")
        for p in paths:
            expanded = os.path.expandvars(p.strip())
            if not expanded.lower().endswith(".exe"):
                raise SettingsError(f"'{app_id}': {p} isn't an .exe.")
            denied, reason = is_executable_hard_denied(expanded)
            if denied:
                raise SettingsError(f"'{app_id}' can't be a known app: {reason}")
        seen.add(app_id)
        clean.append({"id": app_id, "label": str(a.get("label") or app_id)[:60], "paths": [p.strip() for p in paths]})
    data = _read_json(KNOWN_APPS_PATH, {})
    data = data if isinstance(data, dict) else {}
    data["known_apps"] = clean
    _write_json(KNOWN_APPS_PATH, data)
    return load_known_apps_config()


# ── read-only policy view ─────────────────────────────────────────────
def policy_view() -> List[Dict[str, str]]:
    """Every registered tool with its capability, risk tier and what the
    default policy decides. Read-only: nothing here can change them."""
    from app.permission_engine import PermissionEngine, PermissionPolicy
    from app.tool_registry import ToolRegistry, register_default_tools
    registry = ToolRegistry()
    register_default_tools(registry)
    engine = PermissionEngine(PermissionPolicy.default())
    rows = []
    for name in sorted(registry.list_tool_names()):
        d = registry.get(name).definition
        rows.append({"tool": name, "capability": str(d.capability), "risk": d.risk_level.value,
                     "decision": engine.evaluate(d).decision.value})
    return rows


# ── laptop research: private items and the folder review ─────────────────
# Kept in settings.json under "research". Read (only) by app.private_items,
# which the indexer and the research tool use; written only here, by the
# Settings window. Values are the user's own folder, file and name choices.
RESEARCH_KEY = "research"
MAX_PRIVATE_ITEMS = 300


def _clean_private_items(items: Any) -> List[Dict[str, str]]:
    if not isinstance(items, list) or len(items) > MAX_PRIVATE_ITEMS:
        raise SettingsError(f"Private items must be a list of at most {MAX_PRIVATE_ITEMS}.")
    out: List[Dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict) or item.get("kind") not in ("folder", "file", "pattern"):
            raise SettingsError("Each private item is a folder, a file or a name pattern.")
        value = item.get("value")
        if not isinstance(value, str) or not value.strip() or len(value) > 400 or "\x00" in value:
            raise SettingsError("A private item needs a path or pattern (at most 400 characters).")
        value = value.strip()
        if item["kind"] == "pattern":
            if len(value) > 80 or "\\" in value or "/" in value:
                raise SettingsError("A name pattern is a name like *salary* (no folders).")
        else:
            if not os.path.isabs(value):
                raise SettingsError("A private folder or file needs its full path.")
            value = os.path.abspath(value)
        if not any(o["kind"] == item["kind"] and o["value"].lower() == value.lower() for o in out):
            out.append({"kind": item["kind"], "value": value})
    return out


def _research_block() -> Dict[str, Any]:
    data = _read_json(settings_path(), {})
    raw = data.get(RESEARCH_KEY) if isinstance(data, dict) else None
    return dict(raw) if isinstance(raw, dict) else {}


def _save_research_block(block: Dict[str, Any]) -> None:
    data = _read_json(settings_path(), {})
    data = data if isinstance(data, dict) else {}
    data[RESEARCH_KEY] = block
    _write_json(settings_path(), data)


def set_research_private(items: Any) -> List[Dict[str, str]]:
    clean = _clean_private_items(items)
    block = _research_block()
    block["private"] = clean
    _save_research_block(block)
    return clean


def set_research_reviewed(reviewed: bool) -> Dict[str, Any]:
    block = _research_block()
    block["reviewed"] = bool(reviewed)
    if reviewed:
        block.setdefault("private", [])        # confirmed with no private items: an explicit empty list
    block["reviewed_at"] = time.strftime("%Y-%m-%dT%H:%M:%S") if reviewed else ""
    _save_research_block(block)
    return {"reviewed": block["reviewed"], "reviewed_at": block["reviewed_at"]}
