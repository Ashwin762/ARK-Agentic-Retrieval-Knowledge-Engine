"""Automations (demo automation, Part 1): one trigger plus 1 to 5 steps.

This is the "routine" ARK was already built to expect (origin "routine:<id>",
routine_id in the ledger, journal and audit log; the rewind scope "routine"),
not a second system:

  * Stored like setups: in settings.json under "automations", written only by
    the loopback Settings API from ARK's own window (a click). The agent, a
    tool, a file, the model and voice can't create, change or enable one.
  * Ticked like reminders: there is no background thread. The desktop shell
    polls POST /api/v1/agent/automations/tick while ARK is open; nothing runs
    while it is closed. A missed time is offered once at the next start, never
    as a backlog.
  * A trigger NEVER runs or approves anything. It submits an ordinary agent
    task (origin "routine:<id>") whose plan is built here, in code, from the
    stored definition -- re-checked at that moment -- and the normal plan card
    (preview, blast radius, rehearsal, per-step approvals, ledger, rewind) waits
    for the user. The card says why it appeared.
  * File names are untrusted data. They can match a filter (extension, glob)
    and become the path argument of a move; they never add, change or trigger
    steps, never reach the model, and file contents are never read.

Triggers: a new file in a folder (by type and/or name pattern), a time (daily
or chosen weekdays), or "Run now" only. Steps (existing tools and saved setups
only, no new capability): move the new files to a folder; tidy a folder by
file type; run a saved setup; open a known app; prepare an email draft (never
sent: compose_email only opens a draft).
"""

from __future__ import annotations

import fnmatch
import json
import ntpath
import os
import re
import secrets
import stat
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

SETTINGS_KEY = "automations"
PAUSE_KEY = "automations_paused"
MAX_AUTOMATIONS = 20
MAX_STEPS = 5
MAX_FILES_PER_CARD = 40
STABLE_SECONDS = 2.0        # a file's size and time unchanged this long = finished downloading
QUIET_SECONDS = 3.0         # files arriving closer together than this go on one card
ON_TIME_SECONDS = 120       # a time slot later than this is offered as "missed"

AUTOMATION_FIELDS = frozenset({"id", "name", "enabled", "trigger", "steps"})
TRIGGER_FIELDS = {"file": frozenset({"type", "folder", "kinds", "pattern"}),
                  "time": frozenset({"type", "at", "days"}),
                  "manual": frozenset({"type"})}
STEP_FIELDS = {"move": frozenset({"type", "to"}),
               "organise": frozenset({"type", "folder"}),
               "setup": frozenset({"type", "name"}),
               "open_app": frozenset({"type", "app"}),
               "email_draft": frozenset({"type", "to", "subject", "body"})}
STEP_TOOLS = {"move": ("create_folder", "move_file"), "organise": ("create_folder", "move_file"),
              "setup": (), "open_app": ("launch_known_application",), "email_draft": ("compose_email",)}
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
KINDS = {
    "pdf": (".pdf",),
    "image": (".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".heic", ".tif", ".tiff"),
    "document": (".pdf", ".doc", ".docx", ".txt", ".rtf", ".odt", ".md"),
    "spreadsheet": (".xls", ".xlsx", ".csv", ".ods"),
    "presentation": (".ppt", ".pptx", ".odp"),
    "archive": (".zip", ".rar", ".7z"),
    "audio": (".mp3", ".wav", ".flac", ".m4a", ".ogg"),
    "video": (".mp4", ".mov", ".avi", ".mkv", ".webm"),
    "any": (),
}
KIND_LABELS = {"pdf": "PDF", "image": "image", "document": "document", "spreadsheet": "spreadsheet",
               "presentation": "presentation", "archive": "archive", "audio": "audio file", "video": "video",
               "any": "file"}
# Still being written by a browser or a copy, or a temporary/lock file: never a trigger.
PARTIAL_SUFFIXES = (".crdownload", ".part", ".partial", ".tmp", ".download", ".opdownload", ".!ut", ".temp")
PARTIAL_PREFIXES = ("~$", ".~")
# Online-only cloud placeholders (never read, never moved): offline / recall on open / recall on access.
_ONLINE_ONLY = 0x1000 | 0x40000 | 0x400000
_HIDDEN_OR_SYSTEM = 0x2 | 0x4

_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 ]{0,29}$")
_ID_RE = re.compile(r"^a_[0-9a-f]{8}$")
_AT_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_PATTERN_RE = re.compile(r"^[A-Za-z0-9 _\-.*?()\[\]]{1,60}$")
_EMAIL_RE = None   # app.quick_commands.valid_address is the one address check

# The demo's folder ("tidy my demo folder"); anywhere else needs a full path or a known folder.
DEMO_FOLDER = os.getenv("ARK_DEMO_FOLDER", r"C:\ARK-shots\demo")
KNOWN_FOLDERS = ("downloads", "documents", "desktop", "pictures", "music", "videos")

# "Tidy": the same deterministic rules every time (app.bulk_intent expands them per file).
TIDY_RULES = (("Images", KINDS["image"]), ("Documents", (".pdf", ".doc", ".docx", ".txt", ".rtf", ".odt", ".md")),
              ("Spreadsheets", KINDS["spreadsheet"]), ("Presentations", KINDS["presentation"]),
              ("Archives", KINDS["archive"]), ("Audio", KINDS["audio"]), ("Video", KINDS["video"]))

_lock = threading.RLock()


class AutomationError(ValueError):
    pass


# ── storage paths ───────────────────────────────────────────────────────
def settings_path() -> Path:
    override = os.getenv("ARK_SETTINGS_FILE")
    return Path(override) if override else Path.home() / ".ark" / "settings.json"


def state_path() -> Path:
    """What the watcher has seen and which card is waiting. In ~/.ark (no agent tool
    can reach it); still checked on every load, and a run's files are re-checked
    against the definition when the plan is built, so an edited state file can't
    make an automation touch anything it wouldn't match anyway."""
    override = os.getenv("ARK_AUTOMATION_STATE")
    if override:
        return Path(override)
    return settings_path().with_name("automations_state.json")


def _read(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


# ── folders ─────────────────────────────────────────────────────────────
def check_folder(path: Any, where: str, must_exist: bool = True) -> str:
    """A full local folder path ARK may use, resolved; AutomationError otherwise."""
    if not isinstance(path, str) or not path.strip() or len(path) > 260:
        raise AutomationError(f"{where} must be a full folder path")
    raw = path.strip().strip('"')
    if raw.startswith("\\\\") or raw.startswith("//"):
        raise AutomationError(f"{where} must be a folder on this computer, not a network path")
    if not ntpath.isabs(raw) or not re.match(r"^[A-Za-z]:\\", raw.replace("/", "\\")):
        raise AutomationError(f"{where} must be a full path like C:\\Users\\you\\Downloads")
    if any(part == ".." for part in re.split(r"[\\/]", raw)):
        raise AutomationError(f"{where} can't contain '..'")
    from app import file_ops
    try:
        resolved = file_ops.resolve(raw, where)
    except file_ops.FileOpError as e:
        raise AutomationError(f"{where}: {e}")
    if must_exist and not os.path.isdir(resolved):
        raise AutomationError(f"{where} doesn't exist: {resolved}")
    if not must_exist and not os.path.isdir(os.path.dirname(resolved)):
        raise AutomationError(f"{where}: the folder above it doesn't exist")
    if os.path.exists(resolved) and not os.path.isdir(resolved):
        raise AutomationError(f"{where} is a file, not a folder")
    return resolved


def _same(a: str, b: str) -> bool:
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


# ── strict schema (on save, on load, and again when triggered) ─────────
def _only(obj: Dict[str, Any], allowed: Iterable[str], where: str) -> None:
    extra = sorted(set(obj) - set(allowed))
    if extra:
        raise AutomationError(f"{where}: unknown field(s): {', '.join(map(str, extra))}")


def validate_trigger(t: Any) -> Dict[str, Any]:
    if not isinstance(t, dict) or t.get("type") not in TRIGGER_FIELDS:
        raise AutomationError("the trigger must be a new file, a time, or Run now only")
    kind = t["type"]
    _only(t, TRIGGER_FIELDS[kind], "trigger")
    if kind == "manual":
        return {"type": "manual"}
    if kind == "time":
        at = t.get("at")
        if not isinstance(at, str) or not _AT_RE.match(at):
            raise AutomationError("the time must be HH:MM (24-hour)")
        days = t.get("days")
        if not isinstance(days, list) or not days or not all(d in DAYS for d in days) or len(set(days)) != len(days):
            raise AutomationError("days must be a list of mon..sun, at least one")
        return {"type": "time", "at": at, "days": [d for d in DAYS if d in days]}
    folder = check_folder(t.get("folder"), "the watched folder")
    kinds = t.get("kinds", ["any"])
    if not isinstance(kinds, list) or not kinds or not all(k in KINDS for k in kinds) or len(set(kinds)) != len(kinds):
        raise AutomationError(f"file types must be some of: {', '.join(KINDS)}")
    pattern = t.get("pattern")
    if pattern is not None and (not isinstance(pattern, str) or not _PATTERN_RE.match(pattern)):
        raise AutomationError("the name pattern may use letters, digits, spaces, - _ . ( ) [ ] and * ? only")
    if kinds == ["any"] and not pattern:
        raise AutomationError("say which files: a type (like PDF) or a name pattern")
    return {"type": "file", "folder": folder, "kinds": list(kinds), "pattern": pattern or None}


def validate_step(s: Any, trigger: Dict[str, Any], setup_names: Iterable[str], known_apps: Iterable[str]) -> Dict[str, Any]:
    if not isinstance(s, dict) or s.get("type") not in STEP_FIELDS:
        raise AutomationError(f"a step must be one of: {', '.join(STEP_FIELDS)}")
    kind = s["type"]
    _only(s, STEP_FIELDS[kind], f"{kind} step")
    if kind == "move":
        if trigger["type"] != "file":
            raise AutomationError("'move the new files' needs a new-file trigger")
        to = check_folder(s.get("to"), "the move destination", must_exist=False)
        if _same(to, trigger["folder"]):
            raise AutomationError("the move destination can't be the watched folder itself")
        return {"type": "move", "to": to}
    if kind == "organise":
        folder = check_folder(s.get("folder"), "the folder to tidy")
        if trigger["type"] == "file" and _same(folder, trigger["folder"]):
            raise AutomationError("tidying the watched folder would start the automation again")
        return {"type": "organise", "folder": folder}
    if kind == "setup":
        name = s.get("name")
        names = {n.casefold(): n for n in setup_names}
        if not isinstance(name, str) or name.casefold() not in names:
            raise AutomationError(f"there's no saved setup called {name!r}")
        return {"type": "setup", "name": names[name.casefold()]}
    if kind == "open_app":
        app = s.get("app")
        if not isinstance(app, str) or app not in set(known_apps):
            raise AutomationError(f"{app!r} isn't in the known-app list")
        return {"type": "open_app", "app": app}
    from app import quick_commands
    to, subject, body = s.get("to"), s.get("subject"), s.get("body")
    if not isinstance(to, str) or not quick_commands.valid_address(to):
        raise AutomationError("the email address isn't valid")
    if not isinstance(subject, str) or not 1 <= len(subject.strip()) <= 150:
        raise AutomationError("the email subject must be 1-150 characters")
    if not isinstance(body, str) or len(body) > 2000:
        raise AutomationError("the email body must be at most 2000 characters")
    return {"type": "email_draft", "to": to.strip(), "subject": subject.strip(), "body": body}


def _known_apps() -> List[str]:
    try:
        from app import setups
        return list(setups.known_app_ids())
    except Exception:
        return []


def _setup_names() -> List[str]:
    try:
        from app import setups
        return [s["name"] for s in setups.load_setups()[0]]
    except Exception:
        return []


def validate(obj: Any, setup_names: Optional[Iterable[str]] = None,
             known_apps: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """One automation exactly as stored, or AutomationError with the reason."""
    if not isinstance(obj, dict):
        raise AutomationError("an automation must be an object")
    _only(obj, AUTOMATION_FIELDS, "automation")
    aid = obj.get("id")
    if not isinstance(aid, str) or not _ID_RE.match(aid):
        raise AutomationError("bad id")
    name = obj.get("name")
    if not isinstance(name, str) or not _NAME_RE.match(name) or name != " ".join(name.split()):
        raise AutomationError("the name must be 1-30 letters, digits or spaces, starting with a letter")
    enabled = obj.get("enabled", True)
    if not isinstance(enabled, bool):
        raise AutomationError("enabled must be true or false")
    trigger = validate_trigger(obj.get("trigger"))
    steps = obj.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        raise AutomationError(f"an automation needs 1 to {MAX_STEPS} steps")
    names = list(_setup_names() if setup_names is None else setup_names)
    apps = list(_known_apps() if known_apps is None else known_apps)
    clean = [validate_step(s, trigger, names, apps) for s in steps]
    return {"id": aid, "name": name, "enabled": enabled, "trigger": trigger, "steps": clean}


def validate_all(items: Any, **kw) -> Tuple[List[Dict[str, Any]], List[str]]:
    """(valid automations, problems). Each invalid one is rejected on its own."""
    if items is None:
        return [], []
    if not isinstance(items, list):
        return [], ["automations must be a list"]
    out, problems, ids, names = [], [], set(), set()
    for i, obj in enumerate(items[:MAX_AUTOMATIONS * 2]):
        label = obj.get("name") if isinstance(obj, dict) and isinstance(obj.get("name"), str) else f"#{i + 1}"
        try:
            a = validate(obj, **kw)
        except AutomationError as e:
            problems.append(f"automation {label!r} rejected: {e}")
            continue
        if a["id"] in ids or a["name"].casefold() in names:
            problems.append(f"automation {label!r} rejected: the name or id is used twice")
            continue
        if len(out) >= MAX_AUTOMATIONS:
            problems.append(f"automation {label!r} rejected: at most {MAX_AUTOMATIONS}")
            continue
        ids.add(a["id"])
        names.add(a["name"].casefold())
        out.append(a)
    return out, problems


def new_id() -> str:
    return "a_" + secrets.token_hex(4)


def load() -> Tuple[List[Dict[str, Any]], List[str]]:
    data = _read(settings_path(), {})
    items = data.get(SETTINGS_KEY) if isinstance(data, dict) else None
    return validate_all(items)


def paused() -> bool:
    data = _read(settings_path(), {})
    return bool(isinstance(data, dict) and data.get(PAUSE_KEY) is True)


def get(aid: str) -> Optional[Dict[str, Any]]:
    return next((a for a in load()[0] if a["id"] == aid), None)


# ── plain English ───────────────────────────────────────────────────────
def show_path(path: str) -> str:
    """A folder as people say it: "Downloads\\PDFs" for one in the user's own folders
    (and screenshots never show the account name); anything else in full."""
    home = os.path.normcase(os.path.normpath(os.path.expanduser("~")))
    p = os.path.normpath(path)
    if os.path.normcase(p).startswith(home + os.sep):
        return p[len(home) + 1:]
    return p


def _clock(at: str) -> str:
    h, m = map(int, at.split(":"))
    return f"{(h % 12) or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"


def _days_phrase(days: List[str]) -> str:
    if days == list(DAYS):
        return "Every day"
    if days == list(DAYS[:5]):
        return "Every weekday"
    if days == list(DAYS[5:]):
        return "Every weekend day"
    names = [DAY_NAMES[DAYS.index(d)] for d in days]
    return "Every " + (names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1])


def describe_trigger(t: Dict[str, Any]) -> str:
    if t["type"] == "manual":
        return "Only when you press Run now"
    if t["type"] == "time":
        return f"{_days_phrase(t['days'])} at {_clock(t['at'])}"
    what = " or ".join(KIND_LABELS[k] for k in t["kinds"]) if t["kinds"] != ["any"] else "file"
    named = f" named like {t['pattern']}" if t.get("pattern") else ""
    article = "an" if what[:1].lower() in "aeiou" else "a"
    return f"When {article} new {what}{named} lands in {show_path(t['folder'])}"


def describe_step(s: Dict[str, Any]) -> str:
    return {"move": lambda: f"move it to {show_path(s['to'])}",
            "organise": lambda: f"tidy {show_path(s['folder'])} into folders by file type",
            "setup": lambda: f"run the {s['name']} setup",
            "open_app": lambda: f"open {s['app']}",
            "email_draft": lambda: f"prepare an email draft to {s['to']} about \u201c{s['subject']}\u201d (you send it)"}[s["type"]]()


def describe(a: Dict[str, Any]) -> str:
    steps = [describe_step(s) for s in a["steps"]]
    text = steps[0] if len(steps) == 1 else ", then ".join(steps)
    return f"{describe_trigger(a['trigger'])}: {text}. ARK shows a plan card and waits for you."


# ── creating from the user's own words (Part 2) ────────────────────────
_KIND_WORDS = {"pdf": "pdf", "pdfs": "pdf", "image": "image", "images": "image", "photo": "image", "photos": "image",
               "picture": "image", "pictures": "image", "screenshot": "image", "screenshots": "image",
               "document": "document", "documents": "document", "doc": "document", "docs": "document",
               "spreadsheet": "spreadsheet", "spreadsheets": "spreadsheet", "zip": "archive", "zips": "archive",
               "archive": "archive", "archives": "archive", "video": "video", "videos": "video",
               "song": "audio", "songs": "audio", "audio": "audio", "file": "any", "files": "any"}
_DAY_WORDS = {"monday": "mon", "mondays": "mon", "tuesday": "tue", "tuesdays": "tue", "wednesday": "wed",
              "wednesdays": "wed", "thursday": "thu", "thursdays": "thu", "friday": "fri", "fridays": "fri",
              "saturday": "sat", "saturdays": "sat", "sunday": "sun", "sundays": "sun"}

_FILE_RE = re.compile(
    r"^(?:whenever|when|each time|every time|if)\s+(?:a|an|any|new|a new|any new)?\s*"
    r"(?P<kind>[a-z]+?)(?:\s+files?)?\s+"
    r"(?:lands?|arrives?|appears?|shows? up|comes? in|gets? (?:added|saved|downloaded)|is (?:added|saved|downloaded)"
    r"|are (?:added|saved|downloaded)|land|arrive|appear)\s+"
    r"(?:in|into|to|on)\s+(?P<folder>.+?)\s*,?\s*(?:then\s+|please\s+)?"
    r"(?:move|put|file|send)\s+(?:it|them|those|that)\s+(?:in|into|to)\s+(?P<dest>.+?)[.!]?$", re.I)
_DAY = r"(?:mon|tues|wednes|thurs|fri|satur|sun)days?"
_DAYS_PAT = (rf"(?:day|morning|evening|night|afternoon|weekdays?|working day|work day|weekends?|weekend day"
             rf"|{_DAY}(?:\s*(?:,|and|&)\s*{_DAY})*)")
_AT_PAT = r"[0-9]{1,2}(?:[:.][0-9]{2})?\s*(?:am|pm|a\.m\.|p\.m\.)?"
_TIME_RE = re.compile(
    rf"^(?:(?:every|each)\s+(?P<days>{_DAYS_PAT})\s+at\s+(?P<at>{_AT_PAT})"
    rf"|at\s+(?P<at2>{_AT_PAT})\s+(?:every|each)\s+(?P<days2>{_DAYS_PAT}))\s*,?\s+(?P<what>.+?)[.!]?$",
    re.I)
_LOOKS_LIKE = re.compile(r"^(?:whenever|when a|when an|when new|each time|every time|every|each|at \d)|\bautomatic(?:ally)?\b",
                         re.I)


_WHEN_WORDS = re.compile(r"\b(?:lands?|arrives?|appears?|added|saved|downloaded|daily|weekdays?|mornings?|evenings?|"
                         r"o'?clock|\d{1,2}(?::\d{2})?\s*(?:am|pm)|at \d)\b", re.I)
_DO_WORDS = re.compile(r"\b(?:move|put|file|tidy|organi[sz]e|clean|sort|open|start|launch|run|email|draft)\b", re.I)


def looks_like_automation(text: str) -> bool:
    return bool(_LOOKS_LIKE.search((text or "").strip()))


def worth_asking_model(text: str) -> bool:
    """Only wording that names both a when and a what is sent to the model (one call);
    "every planet in the solar system" is just a question."""
    t = (text or "").strip()
    return looks_like_automation(t) and bool(_WHEN_WORDS.search(t)) and bool(_DO_WORDS.search(t))


def folder_from_words(phrase: str, must_exist: bool = True) -> Optional[str]:
    """A folder named in the user's words: a full path, a known folder ("Downloads",
    "my Documents/PDFs"), or "the demo folder". None if it isn't one of those."""
    p = (phrase or "").strip().strip(".,!").strip('"\'')
    p = re.sub(r"^(?:my|the)\s+", "", p, flags=re.I)
    p = re.sub(r"\s+folder$", "", p, flags=re.I).strip()
    if re.match(r"^[A-Za-z]:[\\/]", p):
        cand = p.replace("/", "\\")
    elif p.lower() in ("demo", "demo files", "ark demo"):
        cand = DEMO_FOLDER
    else:
        head, _, rest = p.replace("\\", "/").partition("/")
        if head.lower() not in KNOWN_FOLDERS:
            words = p.split(" ", 1)          # "Documents PDFs"
            if len(words) == 2 and words[0].lower() in KNOWN_FOLDERS and re.match(r"^[\w \-]{1,40}$", words[1]):
                head, rest = words
            else:
                return None
        cand = os.path.join(os.path.expanduser("~"), head.capitalize(), *[x for x in rest.split("/") if x])
    try:
        return check_folder(cand, "folder", must_exist=must_exist)
    except AutomationError:
        return None


def _parse_time(s: str) -> Optional[str]:
    m = re.match(r"^(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?$", s.strip().lower())
    if not m:
        return None
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").replace(".", "")
    if mi > 59 or h > 23 or (ap and not 1 <= h <= 12):
        return None
    if ap == "pm" and h != 12:
        h += 12
    if ap == "am" and h == 12:
        h = 0
    return f"{h:02d}:{mi:02d}"


def _parse_days(s: str) -> Optional[List[str]]:
    s = s.strip().lower()
    if s in ("day", "morning", "evening", "night", "afternoon"):
        return list(DAYS)
    if s in ("weekday", "weekdays", "working day", "work day"):
        return list(DAYS[:5])
    if s in ("weekend", "weekend day", "weekends"):
        return list(DAYS[5:])
    parts = [x for x in re.split(r"\s*(?:,|\band\b|&)\s*", s) if x]
    out = [_DAY_WORDS.get(x) for x in parts]
    if not out or None in out:
        return None
    return [d for d in DAYS if d in out]


def _step_from_words(what: str) -> Optional[Dict[str, Any]]:
    w = what.strip().rstrip(".!")
    m = re.match(r"^(?:tidy(?:\s+up)?|organi[sz]e|clean\s*up|sort(?:\s+out)?)\s+(.+)$", w, re.I)
    if m:
        folder = folder_from_words(m.group(1))
        return {"type": "organise", "folder": folder} if folder else None
    m = re.match(r"^(?:open|start|launch)\s+(.+)$", w, re.I)
    if m:
        target = m.group(1).strip().lower()
        for s in _setup_names():
            if re.sub(r"\s+(?:mode|setup)$", "", target) == s.lower():
                return {"type": "setup", "name": s}
        apps = {a.lower(): a for a in _known_apps()}
        if target in apps:
            return {"type": "open_app", "app": apps[target]}
        return None
    m = re.match(r"^(?:run\s+(?:my\s+|the\s+)?)?(.+?)(?:\s+setup|\s+mode)?$", w, re.I)
    if m:
        for s in _setup_names():
            if m.group(1).strip().lower() == s.lower():
                return {"type": "setup", "name": s}
    return None


def _name_for(trigger: Dict[str, Any], step: Dict[str, Any]) -> str:
    if trigger["type"] == "file" and step["type"] == "move":
        kind = trigger["kinds"][0]
        return {"pdf": "Sort PDFs", "image": "Sort images", "document": "Sort documents"}.get(kind, "Sort new files")
    if step["type"] == "organise":
        return "Tidy " + (os.path.basename(step["folder"]) or "folder")[:24].strip()
    if step["type"] == "setup":
        return f"{step['name']} at {trigger.get('at', '')}".strip()[:30]
    return "My automation"


def _clean_name(name: str) -> str:
    name = re.sub(r"[^A-Za-z0-9 ]+", " ", name)
    name = " ".join(name.split())[:30].strip()
    return name if _NAME_RE.match(name or "") else "My automation"


def parse_text(text: str) -> Optional[Dict[str, Any]]:
    """The common forms, in code. A checked draft (not saved) or None."""
    try:
        draft = _parse_text(text)
        return validate(draft) if draft else None
    except AutomationError:
        return None


def _parse_text(text: str) -> Optional[Dict[str, Any]]:
    t = " ".join(str(text or "").split())
    m = _FILE_RE.match(t)
    if m:
        kind = _KIND_WORDS.get(m.group("kind").lower())
        folder = folder_from_words(m.group("folder"))
        dest = folder_from_words(m.group("dest"), must_exist=False)
        if kind and folder and dest:
            trigger = {"type": "file", "folder": folder, "kinds": [kind], "pattern": None}
            step = {"type": "move", "to": dest}
            return {"id": new_id(), "name": _clean_name(_name_for(trigger, step)), "enabled": True,
                    "trigger": trigger, "steps": [step]}
        return None
    m = _TIME_RE.match(t)
    if m:
        at = _parse_time(m.group("at") or m.group("at2") or "")
        days = _parse_days(m.group("days") or m.group("days2") or "")
        step = _step_from_words(m.group("what"))
        if at and days and step:
            trigger = {"type": "time", "at": at, "days": days}
            return {"id": new_id(), "name": _clean_name(_name_for(trigger, step)), "enabled": True,
                    "trigger": trigger, "steps": [step]}
    return None


MODEL_PROMPT = (
    "Turn the user's request into ONE automation as JSON, nothing else. Schema:\n"
    '{"name": "<1-30 letters/digits/spaces>", "trigger": T, "steps": [S, ...1-5]}\n'
    'T is {"type":"file","folder":"<full path or Downloads/Documents/Desktop/Pictures/Music/Videos>",'
    '"kinds":["pdf"|"image"|"document"|"spreadsheet"|"presentation"|"archive"|"audio"|"video"|"any"],'
    '"pattern":"<glob or null>"} or {"type":"time","at":"HH:MM","days":["mon",...]} or {"type":"manual"}.\n'
    'S is {"type":"move","to":"<folder>"} (file trigger only), {"type":"organise","folder":"<folder>"}, '
    '{"type":"setup","name":"<saved setup>"}, {"type":"open_app","app":"<known app id>"} or '
    '{"type":"email_draft","to":"<address>","subject":"...","body":"..."}.\n'
    'If the request is not an automation, or needs anything else, reply {"none": true}.')


def from_model_reply(raw: Any) -> Optional[Dict[str, Any]]:
    """The model's JSON, checked as strictly as a saved automation. Known folder
    names are turned into paths in code; anything unknown or extra is rejected."""
    if not isinstance(raw, dict) or raw.get("none") is True:
        return None
    if set(raw) - {"name", "trigger", "steps"}:
        raise AutomationError("the model's reply had unknown fields")
    trig = raw.get("trigger")
    steps = raw.get("steps")
    if isinstance(trig, dict) and trig.get("type") == "file" and isinstance(trig.get("folder"), str):
        trig = dict(trig, folder=folder_from_words(trig["folder"]) or trig["folder"])
    if isinstance(steps, list):
        fixed = []
        for s in steps:
            if isinstance(s, dict) and s.get("type") in ("move", "organise"):
                key = "to" if s["type"] == "move" else "folder"
                if isinstance(s.get(key), str):
                    s = dict(s, **{key: folder_from_words(s[key], must_exist=s["type"] == "organise") or s[key]})
            fixed.append(s)
        steps = fixed
    draft = {"id": new_id(), "name": _clean_name(str(raw.get("name") or "My automation")), "enabled": True,
             "trigger": trig, "steps": steps}
    return validate(draft)


# ── settings writes (only the loopback Settings API calls these) ───────
def save_all(items: Any) -> List[Dict[str, Any]]:
    """Replaces the whole list; one invalid automation and nothing is written.
    New ones start their watch from now (files already there never trigger)."""
    for a in items if isinstance(items, list) else []:
        if isinstance(a, dict) and not a.get("id"):
            a["id"] = new_id()
    valid, problems = validate_all(items)
    if problems:
        raise AutomationError("; ".join(problems))
    with _lock:
        data = _read(settings_path(), {})
        data = data if isinstance(data, dict) else {}
        data[SETTINGS_KEY] = valid
        _write(settings_path(), data)
        st = _load_state()
        keep = {a["id"] for a in valid}
        st["automations"] = {k: v for k, v in st["automations"].items() if k in keep}
        _save_state(st)
    return valid


def set_paused(value: bool) -> bool:
    with _lock:
        data = _read(settings_path(), {})
        data = data if isinstance(data, dict) else {}
        data[PAUSE_KEY] = bool(value)
        _write(settings_path(), data)
    return bool(value)


# ── watcher state ───────────────────────────────────────────────────────
def _empty_state() -> Dict[str, Any]:
    return {"automations": {}}


def _valid_fp(v: Any) -> bool:
    return (isinstance(v, list) and len(v) == 2 and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v))


def _check_entry(e: Any) -> Dict[str, Any]:
    """One automation's state; anything malformed is dropped (fail closed: a dropped
    "seen" list means the next tick re-baselines, so nothing old triggers)."""
    out: Dict[str, Any] = {}
    if not isinstance(e, dict):
        return out
    seen = e.get("seen")
    if isinstance(seen, dict) and all(isinstance(k, str) and _valid_fp(v) for k, v in seen.items()):
        out["seen"] = {k: list(v) for k, v in seen.items()}
        out["baseline"] = e.get("baseline") is True
    pend = e.get("pending")
    if isinstance(pend, dict):
        ok = {}
        for k, v in pend.items():
            if isinstance(k, str) and isinstance(v, dict) and _valid_fp(v.get("fp")) and \
                    all(isinstance(v.get(x), (int, float)) for x in ("first", "since")):
                ok[k] = {"fp": list(v["fp"]), "first": float(v["first"]), "since": float(v["since"])}
        out["pending"] = ok
    card = e.get("card")
    if isinstance(card, dict) and isinstance(card.get("task_id"), str) and isinstance(card.get("run_id"), str) \
            and isinstance(card.get("files"), list) and all(isinstance(f, str) for f in card["files"]) \
            and isinstance(card.get("reason"), str):
        out["card"] = {k: card.get(k) for k in ("task_id", "run_id", "files", "reason", "created", "status")}
    if isinstance(e.get("last_slot"), str):
        out["last_slot"] = e["last_slot"]
    if isinstance(e.get("last_result"), dict):
        lr = e["last_result"]
        out["last_result"] = {"status": str(lr.get("status", ""))[:20], "text": str(lr.get("text", ""))[:200],
                              "at": lr.get("at") if isinstance(lr.get("at"), (int, float)) else None}
    return out


def _load_state() -> Dict[str, Any]:
    raw = _read(state_path(), _empty_state())
    st = _empty_state()
    if isinstance(raw, dict) and isinstance(raw.get("automations"), dict):
        st["automations"] = {k: _check_entry(v) for k, v in raw["automations"].items()
                             if isinstance(k, str) and _ID_RE.match(k)}
    return st


def _save_state(st: Dict[str, Any]) -> None:
    _write(state_path(), st)


# ── the folder ──────────────────────────────────────────────────────────
def _partial(name: str) -> bool:
    low = name.lower()
    return low.endswith(PARTIAL_SUFFIXES) or low.startswith(PARTIAL_PREFIXES)


def matches(name: str, trigger: Dict[str, Any]) -> bool:
    """Does a file NAME match the filter? (The name is data: it is only compared.)"""
    if not isinstance(name, str) or not name or name != os.path.basename(name) or _partial(name):
        return False
    ext = os.path.splitext(name)[1].lower()
    kinds = trigger.get("kinds") or ["any"]
    if kinds != ["any"] and not any(ext in KINDS[k] for k in kinds if k != "any") and "any" not in kinds:
        return False
    pattern = trigger.get("pattern")
    return not pattern or fnmatch.fnmatch(name.lower(), pattern.lower())


def scan(trigger: Dict[str, Any]) -> Dict[str, List[float]]:
    """{name: [size, mtime]} of the folder's own matching, finished-looking files.
    Never opens a file; skips links, hidden/system files and online-only placeholders."""
    out: Dict[str, List[float]] = {}
    try:
        it = os.scandir(trigger["folder"])
    except OSError:
        return out
    with it:
        for e in it:
            try:
                if not matches(e.name, trigger) or e.is_symlink():
                    continue
                st = e.stat(follow_symlinks=False)
                if not stat.S_ISREG(st.st_mode):
                    continue
                attrs = getattr(st, "st_file_attributes", 0)
                if attrs & (_ONLINE_ONLY | _HIDDEN_OR_SYSTEM):
                    continue
                out[e.name] = [int(st.st_size), round(float(st.st_mtime), 3)]
            except OSError:
                continue
    return out


def ark_placed() -> Dict[str, Dict[str, Any]]:
    """Files ARK itself put somewhere (moves, copies, rewinds), from the undo journal:
    {normalised path: fingerprint}. A file still matching its fingerprint is ARK's
    own doing and never triggers an automation."""
    try:
        from app import undo_journal
        entries = undo_journal._load()
    except Exception:
        return {}
    out = {}
    for e in entries[-2000:]:
        chk = e.get("check") if isinstance(e, dict) else None
        if isinstance(chk, dict) and chk.get("kind") == "file" and isinstance(chk.get("path"), str):
            out[os.path.normcase(os.path.normpath(chk["path"]))] = chk.get("fingerprint") or {}
    return out


def _is_ark_placed(path: str, placed: Dict[str, Dict[str, Any]]) -> bool:
    fp = placed.get(os.path.normcase(os.path.normpath(path)))
    if fp is None:
        return False
    try:
        from app import file_ops
        return file_ops.unchanged(path, fp) is None if fp else True
    except Exception:
        return True


# ── time ────────────────────────────────────────────────────────────────
def latest_slot(trigger: Dict[str, Any], now: datetime) -> Optional[datetime]:
    """The most recent scheduled time at or before `now` (local), within a week."""
    h, m = map(int, trigger["at"].split(":"))
    for back in range(0, 8):
        day = now - timedelta(days=back)
        slot = day.replace(hour=h, minute=m, second=0, microsecond=0)
        if slot <= now and DAYS[slot.weekday()] in trigger["days"]:
            return slot
    return None


def _when(slot: datetime, now: datetime) -> str:
    day = "today" if slot.date() == now.date() else "yesterday" if slot.date() == (now - timedelta(days=1)).date() \
        else f"on {DAY_NAMES[slot.weekday()]}"
    return f"{_clock(slot.strftime('%H:%M'))} {day}"


# ── the tick ────────────────────────────────────────────────────────────
TERMINAL = {"completed", "failed", "stopped", "cancelled", "denied"}


def _result_text(status: str, files: int) -> str:
    return {"completed": "Done", "stopped": "Cancelled", "cancelled": "Cancelled", "denied": "Cancelled",
            "failed": "Didn't finish", "missing": "Card closed"}.get(status, status.capitalize())


def tick(submit: Callable[[Dict[str, Any], Dict[str, Any]], None],
         task_status: Callable[[str], str],
         now: Optional[float] = None, local_now: Optional[datetime] = None) -> Dict[str, Any]:
    """One look at every automation. `submit(automation, card)` starts the plan card
    (the host does it in the background); `task_status(task_id)` says what became of
    a card. Returns the cards that are waiting now and what started on this tick."""
    now = time.time() if now is None else now
    local_now = datetime.now() if local_now is None else local_now
    started: List[Dict[str, Any]] = []
    queue: List = []
    with _lock:
        items, problems = load()
        st = _load_state()
        is_paused = paused()
        placed = None
        for a in items:
            e = st["automations"].setdefault(a["id"], {})
            card = e.get("card")
            if card:
                status = task_status(card["task_id"])
                if status == "missing" and card.get("status") == "preparing" and \
                        now - float(card.get("created") or now) < 60:
                    status = "preparing"          # the card is still being prepared
                if status in TERMINAL or status == "missing":
                    e["last_result"] = {"status": status, "text": _result_text(status, len(card["files"])), "at": now}
                    seen = e.setdefault("seen", {})
                    for name in card["files"]:
                        p = os.path.join(a["trigger"].get("folder", ""), name)
                        try:
                            s = os.stat(p)
                            seen[name] = [int(s.st_size), round(float(s.st_mtime), 3)]
                        except OSError:
                            seen.pop(name, None)
                    e["card"] = None
                    card = None
                elif status in ("waiting", "running"):
                    card["status"] = status
            trig = a["trigger"]
            if trig["type"] == "file":
                listing = scan(trig)
                if not e.get("baseline"):
                    e["seen"], e["baseline"], e["pending"] = listing, True, {}
                    continue
                seen, pending = e.setdefault("seen", {}), e.setdefault("pending", {})
                for name in list(seen):
                    if name not in listing:
                        seen.pop(name)
                for name in list(pending):
                    if name not in listing:
                        pending.pop(name)
                if placed is None:
                    placed = ark_placed()
                in_card = set(card["files"]) if card else set()
                for name, fp in listing.items():
                    if name in in_card or seen.get(name) == fp:
                        continue
                    if _is_ark_placed(os.path.join(trig["folder"], name), placed):
                        seen[name] = fp            # ARK's own move or rewind: never a trigger
                        pending.pop(name, None)
                        continue
                    p = pending.get(name)
                    if p is None:
                        pending[name] = {"fp": fp, "first": now, "since": now}
                    elif p["fp"] != fp:
                        p["fp"], p["since"] = fp, now   # still growing: wait for it to settle
                if card or not a["enabled"] or is_paused or not pending:
                    continue
                settled = all(now - p["since"] >= STABLE_SECONDS for p in pending.values())
                quiet = now - max(p["first"] for p in pending.values()) >= QUIET_SECONDS
                if not (settled and quiet):
                    continue
                names = sorted(pending)[:MAX_FILES_PER_CARD]
                for n in names:
                    pending.pop(n)
                n = len(names)
                reason = f"Your automation \u2018{a['name']}\u2019 found {n} new file{'s' if n != 1 else ''}."
                e["card"] = _start(a, names, reason, now, queue)
                started.append({"id": a["id"], "name": a["name"], **e["card"]})
            elif trig["type"] == "time":
                slot = latest_slot(trig, local_now)
                if slot is None:
                    continue
                key = slot.isoformat(timespec="minutes")
                if "last_slot" not in e:
                    e["last_slot"] = key          # new: start from now, never a backlog
                    continue
                if key <= e["last_slot"]:
                    continue
                e["last_slot"] = key              # only the latest slot is ever offered, once
                if not a["enabled"] or is_paused:
                    continue
                if card:
                    e["last_result"] = {"status": "skipped", "at": now,
                                        "text": f"Skipped {_clock(trig['at'])}: the last card was still waiting"}
                    continue
                late = (local_now - slot).total_seconds() > ON_TIME_SECONDS
                reason = (f"Your automation \u2018{a['name']}\u2019 was due at {_when(slot, local_now)} while ARK "
                          f"was closed. Run it now?" if late else
                          f"Your automation \u2018{a['name']}\u2019 runs at {_clock(trig['at'])}.")
                e["card"] = _start(a, [], reason, now, queue)
                started.append({"id": a["id"], "name": a["name"], **e["card"]})
        st["automations"] = {k: v for k, v in st["automations"].items() if any(a["id"] == k for a in items)}
        _save_state(st)
        result = {"paused": is_paused, "started": started, "waiting": waiting(st, items), "problems": problems}
    for a, card in queue:
        submit(a, card)
    return result


def _start(a: Dict[str, Any], files: List[str], reason: str, now: float, queue: List) -> Dict[str, Any]:
    """A new card record. It is submitted only after the state holding it is saved
    (the plan is built from that saved state)."""
    card = {"task_id": f"task_auto_{secrets.token_hex(6)}", "run_id": secrets.token_hex(8), "files": list(files),
            "reason": reason, "created": now, "status": "preparing"}
    queue.append((a, dict(card)))
    return card


def waiting(st: Optional[Dict[str, Any]] = None, items: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    st = _load_state() if st is None else st
    items = load()[0] if items is None else items
    out = []
    for a in items:
        card = (st["automations"].get(a["id"]) or {}).get("card")
        if card:
            out.append({"id": a["id"], "name": a["name"], "task_id": card["task_id"], "reason": card["reason"],
                        "status": card.get("status") or "preparing", "files": len(card["files"])})
    return out


def run_now(aid: str, submit) -> Dict[str, Any]:
    """The user pressed Run now (a click in ARK's window). Prepares the card; never runs it."""
    with _lock:
        a = get(aid)
        if a is None:
            raise AutomationError("there's no such automation")
        st = _load_state()
        e = st["automations"].setdefault(aid, {})
        if e.get("card"):
            raise AutomationError("a card from this automation is already waiting for you")
        files: List[str] = []
        if a["trigger"]["type"] == "file":
            listing = scan(a["trigger"])
            seen = e.get("seen") or {}
            files = sorted(n for n, fp in listing.items() if seen.get(n) != fp)[:MAX_FILES_PER_CARD]
            if not files and any(s["type"] == "move" for s in a["steps"]):
                raise AutomationError(f"there are no new matching files in {a['trigger']['folder']}")
            for n in files:
                (e.get("pending") or {}).pop(n, None)
            e.setdefault("seen", e.get("seen") or {})
            e["baseline"] = True
        reason = f"You ran your automation \u2018{a['name']}\u2019" + (
            f" ({len(files)} new file{'s' if len(files) != 1 else ''})." if files else ".")
        queue: List = []
        e["card"] = _start(a, files, reason, time.time(), queue)
        _save_state(st)
        out = {"id": aid, "name": a["name"], **e["card"]}
    for auto, card in queue:
        submit(auto, card)
    return out


def status_list() -> List[Dict[str, Any]]:
    """For the Automations page: each automation, in plain English, with its last result."""
    items, _ = load()
    st = _load_state()
    out = []
    for a in items:
        e = st["automations"].get(a["id"]) or {}
        out.append({**a, "trigger_text": describe_trigger(a["trigger"]),
                    "steps_text": [describe_step(s) for s in a["steps"]], "summary": describe(a),
                    "last_result": e.get("last_result"),
                    "waiting": bool(e.get("card")), "task_id": (e.get("card") or {}).get("task_id")})
    return out


# ── the plan (built when the card is prepared; everything re-checked here) ──
def run_files(a: Dict[str, Any], run_id: str) -> Tuple[List[str], str]:
    """The run's files as full paths and its reason. Each name must still be a plain
    name, directly in the watched folder, matching the filter, a regular local file
    (not online-only, not ARK's own placement). Anything else is dropped."""
    st = _load_state()
    card = (st["automations"].get(a["id"]) or {}).get("card")
    if not card or card.get("run_id") != run_id:
        raise AutomationError("this automation run is no longer waiting")
    if a["trigger"]["type"] != "file":
        return [], card["reason"]
    listing = scan(a["trigger"])
    placed = ark_placed()
    out = []
    for name in card["files"]:
        if name in listing and matches(name, a["trigger"]):
            p = os.path.join(a["trigger"]["folder"], name)
            if not _is_ark_placed(p, placed):
                out.append(p)
    return out, card["reason"]


def tidy_intent() -> Dict[str, Any]:
    return {"summary": "Tidy by file type",
            "rules": [{"match": {"extension": list(exts)}, "action": "move", "target": folder}
                      for folder, exts in TIDY_RULES]}


def plan_rows(aid: str, run_id: str) -> Tuple[Dict[str, Any], List[Dict[str, Any]], str, List[str]]:
    """(automation, rows [{tool, arguments, description}], reason, notes). The
    definition is loaded and validated again now; an automation that was removed,
    switched off, or no longer passes the check makes no plan."""
    a = get(aid)
    if a is None:
        raise AutomationError("this automation was removed or no longer passes the check")
    if paused():
        raise AutomationError("automations are paused")
    files, reason = run_files(a, run_id)
    rows: List[Dict[str, Any]] = []
    notes: List[str] = []
    for step in a["steps"]:
        kind = step["type"]
        if kind == "move":
            if not files:
                notes.append("No new files are left to move (they were moved or removed).")
                continue
            if not os.path.isdir(step["to"]):
                rows.append({"tool": "create_folder", "arguments": {"path": step["to"]},
                             "description": f"Make the folder {step['to']}"})
            for p in files:
                rows.append({"tool": "move_file",
                             "arguments": {"source": p, "destination": os.path.join(step["to"], os.path.basename(p))},
                             "description": f"Move {os.path.basename(p)} to {step['to']}"})
        elif kind == "organise":
            from app import bulk_intent
            intent = bulk_intent.validate_intent(tidy_intent())
            listing = bulk_intent.read_listing(step["folder"])
            exp = bulk_intent.expand(intent, listing)
            for s in exp.steps:
                rows.append({"tool": s["tool_name"], "arguments": dict(s["arguments"]),
                             "description": s.get("description") or s["tool_name"]})
            if exp.untouched:
                notes.append(f"{len(exp.untouched)} file(s) of other types are left alone.")
        elif kind == "setup":
            from app import setups
            stored = {s["name"]: s for s in setups.load_setups()[0]}
            if step["name"] not in stored:
                raise AutomationError(f"the {step['name']} setup no longer exists")
            for r in setups.steps_for(stored[step["name"]]):
                rows.append({"tool": r["tool"], "arguments": dict(r["arguments"]), "description": r["description"]})
        elif kind == "open_app":
            rows.append({"tool": "launch_known_application", "arguments": {"app_id": step["app"]},
                         "description": f"Open {step['app']}"})
        elif kind == "email_draft":
            rows.append({"tool": "compose_email",
                         "arguments": {"to": step["to"], "subject": step["subject"], "body": step["body"]},
                         "description": f"Prepare an email draft to {step['to']} (you send it)"})
    return a, rows, reason, notes


# ── the host side (the agent API's tick and the Settings API's Run now) ──
def submitter(host, background: bool = True) -> Callable[[Dict[str, Any], Dict[str, Any]], None]:
    """Prepares an automation's plan card (in the background in the app; in line in
    tests). The task stops at the card (waiting_for_approval); nothing here approves
    or runs a step."""
    def submit(auto: Dict[str, Any], card: Dict[str, Any]) -> None:
        def go():
            try:
                host.submit_task(goal=f"Automation {auto['name']}",
                                 context={"origin": f"routine:{auto['id']}", "routine_id": auto["id"],
                                          "automation_run": card["run_id"]},
                                 task_id=card["task_id"])
            except Exception as e:     # the card's status says what happened
                print(f"[automations] {auto['name']}: card not prepared ({type(e).__name__}: {e})")
        if not background:
            go()
            return
        threading.Thread(target=go, name=f"automation-{auto['id']}", daemon=True).start()
    return submit


def task_status_fn(host) -> Callable[[str], str]:
    def status_of(task_id: str) -> str:
        try:
            st = host.get_task(task_id).status.value
        except Exception:
            return "missing"
        return {"waiting_for_approval": "waiting", "pending": "running", "running": "running"}.get(st, st)
    return status_of
