"""
The user's permission policy (docs/proposal_system_control.md section 2).

Per capability: Allow / Ask / Deny, optionally narrowed by a scope (folders,
apps or sites), on top of a trust profile (Cautious / Balanced / Power user).
The engine (app.permission_engine) consults this layer only after the
floor (app.policy_floor) and the default policy, and:

  * a user Deny or Ask can tighten anything;
  * a user Allow only turns a default ASK into ALLOW, never a DENY, never a
    floor capability (F1/F2), never a CRITICAL tool;
  * Allow is limited by a ceiling: LOW and MEDIUM tools may be allowed,
    HIGH only with a matching scope AND only in the Power user profile;
  * in a tainted turn (untrusted content in the model's context, context
    flag "tainted"), Allows and grants above LOW don't apply.

Storage: %USERPROFILE%\\.ark\\policy.json (ARK_POLICY_PATH overrides),
signed with HMAC-SHA256. The key is a random 32-byte secret in Windows
Credential Manager. A file whose signature doesn't verify loads the
Cautious profile with no user entries, and status() reports it so the tray
can warn.

Write path: save_user_policy() is called ONLY by api/settings_api.py's
PUT /api/v1/settings/permissions, behind the loopback check, the
X-ARK-Settings header, an allowed browser Origin and a one-time confirm
token from the Settings window's confirmation dialog. No tool, LLM output,
voice transcript or approval reaches it (tests/test_policy_floor.py checks
the import graph), and every agent file tool is hard-denied from ~/.ark
(app.path_safety, floor rule F6).
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from app import policy_floor

VERSION = 1
PROFILES = ("cautious", "balanced", "power_user")
PROFILE_LABELS = {"cautious": "Cautious", "balanced": "Balanced", "power_user": "Power user"}
DEFAULT_PROFILE = "balanced"
DECISIONS = ("allow", "ask", "deny")
RISKS = ("low", "medium", "high")
SCOPE_KINDS = ("folders", "apps", "sites")
KEYRING_SERVICE = "ARK"
KEY_NAME = "policy_mac_key"

_RISK_RANK = {"low": 1, "medium": 2, "high": 3, "critical": 4}

# ── capability catalogue ────────────────────────────────────────────────
# (capability, label, group, scope kind or None). Planned capabilities (S2-S6)
# are listed so profiles and the Settings page can show them; they have no
# tools until their phase ships and their ARK_ALLOW_* flag is turned on.
_CATALOGUE = (
    ("filesystem.read", "Read files in ARK's sandbox", "Files", None),
    ("filesystem.list", "List ARK's sandbox", "Files", None),
    ("filesystem.search", "Search file names", "Files", None),
    ("filesystem.search_contents", "Search inside files in watched folders", "Files", None),
    ("filesystem.write", "Write files in ARK's sandbox", "Files", None),
    ("filesystem.read_unrestricted", "Read any file on the disk", "Files", "folders"),
    ("filesystem.read_scoped", "Read text files", "Files", "folders"),
    ("filesystem.create", "Create files and folders", "Files", "folders"),
    ("filesystem.copy", "Copy files", "Files", "folders"),
    ("filesystem.move", "Move and rename files", "Files", "folders"),
    ("filesystem.recycle", "Delete files (to the Recycle Bin)", "Files", "folders"),
    ("filesystem.recycle_restore", "Restore from the Recycle Bin", "Files", "folders"),
    ("filesystem.write_unrestricted", "Overwrite any file", "Files", None),
    ("filesystem.delete", "Permanently delete files", "Files", None),
    ("document.qa", "Answer questions about a document", "Documents and web", None),
    ("document.discovery", "Find and read documents in watched folders", "Documents and web", None),
    ("audio.qa", "Transcribe and answer about an audio file", "Documents and web", None),
    ("audio.discovery", "Find audio in watched folders", "Documents and web", None),
    ("web.search", "Search the web", "Documents and web", None),
    ("knowledge_graph.read", "Read ARK's knowledge graph", "Documents and web", None),
    ("code.analyze", "Analyse code", "Code", None),
    ("python.execute", "Run Python in ARK's sandbox", "Code", None),
    ("mcp.invoke", "Use connected MCP tools", "Code", None),
    ("assistant.reminder_read", "Read reminders", "Assistant", None),
    ("assistant.reminder_write", "Create reminders and timers", "Assistant", None),
    ("assistant.notes_read", "Read notes", "Assistant", None),
    ("assistant.notes_write", "Write notes", "Assistant", None),
    ("assistant.notify", "Show ARK notifications", "Assistant", None),
    ("assistant.undo", "Undo ARK's last actions", "Assistant", None),
    ("system.clock_read", "Tell the time and date", "System", None),
    ("system.volume_control", "Change volume", "System", None),
    ("system.brightness_control", "Change brightness", "System", None),
    ("system.media_control", "Play, pause, next track", "System", None),
    ("system.device_control", "Wi-Fi, Bluetooth, focus assist (experimental), power mode (experimental), lock screen", "System", None),
    ("system.process", "List and end programs (planned)", "System", "apps"),
    ("desktop.read", "See which apps are open", "Apps and windows", None),
    ("desktop.launch_known_app", "Open apps from your known-apps list", "Apps and windows", "apps"),
    ("desktop.launch_app", "Open any other app", "Apps and windows", None),
    ("desktop.window", "Focus, move, resize and close windows", "Apps and windows", "apps"),
    ("desktop.ui_query", "Read an app's buttons and fields", "Apps and windows", "apps"),
    ("desktop.input", "Click, type and press shortcuts in apps", "Apps and windows", "apps"),
    ("desktop.clipboard_read", "Read the clipboard", "Apps and windows", None),
    ("desktop.clipboard_write", "Write to the clipboard", "Apps and windows", None),
    ("desktop.screen_read", "Look at the screen", "Apps and windows", None),
    ("desktop.open_url", "Open a web page in your browser", "Browser", "sites"),
    ("browser.control", "Drive ARK's own browser", "Browser", "sites"),
    ("calendar.read", "Read your Google Calendar", "Google", None),
    ("email.read", "Read your Gmail (summaries)", "Google", None),
    ("system.shell", "Run PowerShell commands (planned)", "Always click", None),
    ("system.install", "Install or uninstall apps (planned)", "Always click", None),
    ("system.registry", "Read or change the registry (planned)", "Always click", None),
    ("system.security", "Windows security status and scans (planned)", "Always click", None),
    ("messaging.send", "Send messages or email (not planned)", "Always click", None),
    ("payment.make", "Payments and purchases (not planned)", "Always click", None),
    ("credentials.read", "Read saved passwords (not planned)", "Always click", None),
    ("system.shutdown", "Shut down", "Never", None),
    ("system.reboot", "Restart", "Never", None),
    ("system.format", "Format a drive", "Never", None),
)
CATALOGUE = {row[0]: {"capability": row[0], "label": row[1], "group": row[2], "scope_kind": row[3]}
             for row in _CATALOGUE}

# ── profiles ────────────────────────────────────────────────────────────
# Only new (S2+) capabilities have preset entries: today's capabilities keep
# today's defaults in every profile until the user changes them.
_F1_DENY = {cap: {"decision": "deny"} for cap in CATALOGUE if policy_floor.requires_click(cap)}
PRESETS = {
    "cautious": {
        "desktop.window": {"decision": "ask"},
        "filesystem.create": {"decision": "ask"},
        "filesystem.copy": {"decision": "ask"},
        "filesystem.move": {"decision": "ask"},
        "filesystem.recycle": {"decision": "ask"},
        "system.device_control": {"decision": "ask"},
        "assistant.notify": {"decision": "ask"},
        "system.process": {"decision": "ask"},
        "desktop.input": {"decision": "deny"},
        "browser.control": {"decision": "deny"},
        **_F1_DENY,
    },
    "balanced": {
        "desktop.window": {"decision": "allow", "max_risk": "low"},
        "system.device_control": {"decision": "allow", "max_risk": "low"},
        "assistant.notify": {"decision": "allow", "max_risk": "low"},
        # undo_action only looks things up; the inverse it returns is
        # permission-checked as its own action.
        "assistant.undo": {"decision": "allow", "max_risk": "low"},
    },
    "power_user": {
        "desktop.window": {"decision": "allow", "max_risk": "medium"},
        "system.device_control": {"decision": "allow", "max_risk": "medium"},
        "assistant.notify": {"decision": "allow"},
        "assistant.undo": {"decision": "allow"},
        "filesystem.create": {"decision": "allow", "scope_required": True},
        "filesystem.copy": {"decision": "allow", "scope_required": True},
        "filesystem.move": {"decision": "allow", "scope_required": True},
        "filesystem.recycle": {"decision": "allow", "scope_required": True},
        "system.process": {"decision": "allow", "scope_required": True},
        "desktop.input": {"decision": "allow", "scope_required": True},
    },
}

# Argument names a scope is checked against. A scoped Allow with no
# recognisable target in the arguments does not apply (falls back to Ask).
_SCOPE_ARGUMENT_KEYS = {
    "folders": ("path", "paths", "file_path", "source", "destination", "dest", "folder", "directory", "target",
                "original_path"),
    "apps": ("app_id", "app", "application", "process_image"),
    "sites": ("url", "domain", "site"),
}

_HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
_APP_RE = re.compile(r"^[A-Za-z0-9_.\- ]{1,80}$")


class PolicyValidationError(ValueError):
    def __init__(self, problems: List[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


# ── validation ──────────────────────────────────────────────────────────
def _validate_scope_values(kind: str, values: Any, problems: List[str], cap: str) -> List[str]:
    if values is None:
        return []
    if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
        problems.append(f"{cap}: {kind} must be a list of text values.")
        return []
    cleaned = []
    for v in (x.strip() for x in values):
        if not v:
            continue
        if kind == "folders":
            if not os.path.isabs(v):
                problems.append(f"{cap}: '{v}' isn't a full folder path.")
                continue
            from app.path_safety import is_path_hard_denied
            denied, _ = is_path_hard_denied(v)
            if denied:
                problems.append(f"{cap}: '{v}' is a protected location and can't be allowed.")
                continue
        elif kind == "sites":
            host = v.lower()
            if "://" in host:
                host = (urlparse(host).hostname or "")
            if not _HOST_RE.match(host):
                problems.append(f"{cap}: '{v}' isn't a website name like example.com.")
                continue
            v = host
        elif kind == "apps":
            if not _APP_RE.match(v):
                problems.append(f"{cap}: '{v}' isn't an app name like code.exe.")
                continue
        cleaned.append(v)
    return cleaned


def validate_entry(cap: Any, entry: Any) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    problems: List[str] = []
    if not isinstance(cap, str) or cap not in CATALOGUE:
        return None, [f"'{cap}' isn't a capability ARK knows."]
    if not isinstance(entry, dict):
        return None, [f"{cap}: setting must be an object."]
    decision = entry.get("decision")
    if decision not in DECISIONS:
        return None, [f"{cap}: decision must be allow, ask or deny."]
    if policy_floor.is_always_denied(cap) and decision != "deny":
        return None, [f"{cap}: never allowed in ARK (fixed safety rule); it can only be Deny."]
    if policy_floor.requires_click(cap) and decision == "allow":
        return None, [f"{cap}: always asks with an on-screen click (fixed safety rule); it can be Ask or Deny."]
    out: Dict[str, Any] = {"decision": decision}
    max_risk = entry.get("max_risk")
    if max_risk is not None:
        if max_risk not in RISKS:
            return None, [f"{cap}: max_risk must be low, medium or high."]
        out["max_risk"] = max_risk
    if entry.get("scope_required") is True:
        out["scope_required"] = True
    kind = CATALOGUE[cap]["scope_kind"]
    for k in SCOPE_KINDS:
        if k in entry and entry[k]:
            if k != kind:
                problems.append(f"{cap}: can't be limited by {k}.")
                continue
            values = _validate_scope_values(k, entry[k], problems, cap)
            if values:
                out[k] = values
    if problems:
        return None, problems
    return out, []


def validate_policy(profile: Any, capabilities: Any) -> Tuple[str, Dict[str, Dict], List[str]]:
    """Returns (profile, accepted entries, problems). Never raises."""
    problems: List[str] = []
    if profile not in PROFILES:
        problems.append(f"Unknown profile '{profile}'.")
        profile = "cautious"
    accepted: Dict[str, Dict] = {}
    if capabilities is None:
        capabilities = {}
    if not isinstance(capabilities, dict):
        return profile, {}, problems + ["capabilities must be an object."]
    for cap, entry in capabilities.items():
        ok, errs = validate_entry(cap, entry)
        if ok is None:
            problems.extend(errs)
        else:
            accepted[cap] = ok
    return profile, accepted, problems


# ── the policy object ───────────────────────────────────────────────────
class UserPolicy:
    """Immutable snapshot. decide() is what the permission engine calls."""

    def __init__(self, profile: str = DEFAULT_PROFILE, user_entries: Optional[Dict[str, Dict]] = None,
                 status: Optional[Dict[str, Any]] = None, rejected: Optional[List[str]] = None,
                 updated_at: Optional[str] = None):
        self.profile = profile if profile in PROFILES else "cautious"
        self.user_entries = {k: dict(v) for k, v in (user_entries or {}).items()}
        effective = {k: dict(v) for k, v in PRESETS[self.profile].items()}
        effective.update(self.user_entries)
        self.entries = effective
        self.status = dict(status or {"tampered": False, "message": None, "source": "defaults"})
        self.rejected = list(rejected or [])
        self.updated_at = updated_at

    def body(self) -> Dict[str, Any]:
        return {"version": VERSION, "profile": self.profile, "capabilities": self.user_entries}

    def decide(self, tool_definition: Any, arguments: Optional[Dict[str, Any]], context: Optional[Dict[str, Any]],
               grant_store: Any = None) -> Optional[Tuple[str, str]]:
        """Returns (decision, source) or None when the user policy has no
        opinion. decision is "allow" / "ask" / "deny"; source is
        "user_policy" or "grant:<id>"."""
        cap = getattr(tool_definition, "capability", "")
        arguments = arguments if isinstance(arguments, dict) else {}
        tainted = bool(isinstance(context, dict) and context.get("tainted") is True)
        entry = self.entries.get(cap)
        if policy_floor.is_floor_capability(cap):
            # F5: the user may only tighten floor capabilities.
            if entry and entry.get("decision") == "deny":
                return "deny", "user_policy"
            return None
        if entry:
            decision = entry.get("decision")
            if decision == "deny":
                return "deny", "user_policy"
            if decision == "ask":
                return "ask", "user_policy"
            if decision == "allow" and self._allow_applies(entry, tool_definition, arguments, tainted):
                return "allow", "user_policy"
        if grant_store is not None:
            for grant in grant_store.for_capability(cap):
                scope = {grant.scope_kind: list(grant.values), "scope_required": True}
                if self._allow_applies(scope, tool_definition, arguments, tainted):
                    return "allow", f"grant:{grant.grant_id}"
        return None

    def _allow_applies(self, entry: Dict[str, Any], tool_definition: Any, arguments: Dict[str, Any],
                       tainted: bool) -> bool:
        risk = _risk_rank(getattr(tool_definition, "risk_level", None))
        if risk >= 4:
            return False                              # CRITICAL: never (F3)
        if tainted and risk > 1:
            return False                              # taint: nothing above LOW
        max_risk = entry.get("max_risk")
        if max_risk and risk > _RISK_RANK[max_risk]:
            return False
        kind = CATALOGUE.get(getattr(tool_definition, "capability", ""), {}).get("scope_kind")
        scope = entry.get(kind) if kind else None
        scoped = bool(scope) or entry.get("scope_required") is True
        if risk == 3:                                 # HIGH: Power user + matching scope only
            if self.profile != "power_user" or not scope:
                return False
            return scope_matches(kind, arguments, scope)
        if scoped:
            return bool(scope) and scope_matches(kind, arguments, scope)
        return True


def _risk_rank(risk_level: Any) -> int:
    value = getattr(risk_level, "value", risk_level)
    return _RISK_RANK.get(str(value).strip().lower(), 3) if value is not None else 3


def _scope_targets(kind: str, arguments: Dict[str, Any]) -> List[str]:
    out: List[str] = []
    for key in _SCOPE_ARGUMENT_KEYS[kind]:
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            out.append(value.strip())
        elif isinstance(value, list):
            out.extend(v.strip() for v in value if isinstance(v, str) and v.strip())
    return out


def _norm_path(p: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(p)))


def _host(value: str) -> str:
    v = value.strip().lower()
    if "://" in v:
        return urlparse(v).hostname or ""
    return v.split("/")[0].split(":")[0]


def scope_matches(kind: Optional[str], arguments: Dict[str, Any], scope: List[str]) -> bool:
    """True only if the arguments name at least one target and EVERY target
    is inside the scope."""
    if kind not in SCOPE_KINDS or not scope:
        return False
    targets = _scope_targets(kind, arguments)
    if not targets:
        return False
    if kind == "folders":
        roots = []
        for folder in scope:
            try:
                roots.append(_norm_path(folder))
            except Exception:
                continue
        for t in targets:
            try:
                p = _norm_path(t)
            except Exception:
                return False
            if not any(p == r or p.startswith(r.rstrip(os.sep) + os.sep) for r in roots):
                return False
        return True
    if kind == "apps":
        allowed = {s.lower() for s in scope}
        return all(os.path.basename(t).lower() in allowed for t in targets)
    if kind == "sites":
        sites = [s.lower() for s in scope]
        for t in targets:
            h = _host(t)
            if not h or not any(h == s or h.endswith("." + s) for s in sites):
                return False
        return True
    return False


# ── signing and storage ─────────────────────────────────────────────────
def policy_path() -> Path:
    override = os.getenv("ARK_POLICY_PATH")
    return Path(override) if override else Path.home() / ".ark" / "policy.json"


def _keyring():
    import keyring
    return keyring


def _get_key(kr=None, create: bool = False) -> Optional[bytes]:
    kr = kr or _keyring()
    try:
        stored = kr.get_password(KEYRING_SERVICE, KEY_NAME)
    except Exception:
        stored = None
    if stored:
        try:
            key = base64.b64decode(stored)
            if len(key) == 32:
                return key
        except Exception:
            pass
    if not create:
        return None
    key = secrets.token_bytes(32)
    kr.set_password(KEYRING_SERVICE, KEY_NAME, base64.b64encode(key).decode("ascii"))
    return key


def delete_key(kr=None) -> None:
    try:
        (kr or _keyring()).delete_password(KEYRING_SERVICE, KEY_NAME)
    except Exception:
        pass


def _canonical(body: Dict[str, Any]) -> bytes:
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _mac(key: bytes, body: Dict[str, Any]) -> str:
    return hmac.new(key, _canonical(body), hashlib.sha256).hexdigest()


TAMPERED_MESSAGE = ("Your ARK permission settings were changed outside Settings, so ARK reset to Cautious. "
                    "Open Settings > Permissions to review them.")


def load_from_path(path: Path, kr=None) -> UserPolicy:
    path = Path(path)
    if not path.exists():
        return UserPolicy(DEFAULT_PROFILE, status={"tampered": False, "message": None, "source": "defaults"})
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("not an object")
    except Exception:
        return _tampered()
    mac = raw.get("mac")
    body = {k: raw.get(k) for k in ("version", "profile", "capabilities", "updated_at")}
    key = _get_key(kr, create=False)
    if key is None or not isinstance(mac, str) or not hmac.compare_digest(_mac(key, body), mac):
        return _tampered()
    profile, accepted, problems = validate_policy(body.get("profile"), body.get("capabilities"))
    return UserPolicy(profile, accepted, status={"tampered": False, "message": None, "source": "file"},
                      rejected=problems, updated_at=body.get("updated_at"))


def _tampered() -> UserPolicy:
    return UserPolicy("cautious", {}, status={"tampered": True, "message": TAMPERED_MESSAGE, "source": "file"})


def write_policy_file(path: Path, profile: str, capabilities: Dict[str, Dict], kr=None) -> Dict[str, Any]:
    body = {"version": VERSION, "profile": profile, "capabilities": capabilities,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    key = _get_key(kr, create=True)
    data = dict(body, mac=_mac(key, body))
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return body


# ── the live policy (backend process) ───────────────────────────────────
_current = UserPolicy(DEFAULT_PROFILE)
_current_lock = threading.Lock()


def current() -> UserPolicy:
    with _current_lock:
        return _current


def _set_current(policy: UserPolicy) -> None:
    global _current
    with _current_lock:
        _current = policy


def status() -> Dict[str, Any]:
    return dict(current().status)


def load_at_startup(kr=None) -> UserPolicy:
    """Backend startup. The test suite sets ARK_SKIP_USER_SETTINGS=1, so it
    never reads the developer's real policy or Credential Manager (unless a
    test points ARK_POLICY_PATH at its own file)."""
    if os.getenv("ARK_SKIP_USER_SETTINGS", "").strip() == "1" and not os.getenv("ARK_POLICY_PATH"):
        policy = UserPolicy(DEFAULT_PROFILE, status={"tampered": False, "message": None, "source": "skipped"})
    else:
        try:
            policy = load_from_path(policy_path(), kr)
        except Exception:
            policy = _tampered()
        if policy.status.get("tampered"):
            try:
                from app.activity_log import log_policy_event
                log_policy_event(event="policy_tampered", profile="cautious", capabilities=[], approval_channel="none")
            except Exception:
                pass
    _set_current(policy)
    return policy


def save_user_policy(profile: str, capabilities: Dict[str, Dict], kr=None) -> UserPolicy:
    """The ONLY writer of the policy file. Called only by the Settings API
    after the confirm-token check."""
    profile_ok, accepted, problems = validate_policy(profile, capabilities)
    if problems:
        raise PolicyValidationError(problems)
    body = write_policy_file(policy_path(), profile_ok, accepted, kr)
    policy = UserPolicy(profile_ok, accepted, status={"tampered": False, "message": None, "source": "file"},
                        updated_at=body["updated_at"])
    _set_current(policy)
    return policy


def decide_for_engine(tool_definition: Any, arguments: Optional[Dict[str, Any]],
                      context: Optional[Dict[str, Any]]) -> Optional[Tuple[str, str]]:
    """What the live backend's PermissionEngine calls."""
    from app import grants
    return current().decide(tool_definition, arguments, context, grants.store())


# ── comparing policies (for the Settings confirmation dialog) ───────────
def effective_decision(policy: UserPolicy, cap: str) -> str:
    entry = policy.entries.get(cap)
    return entry["decision"] if entry else "default"


def diff(old: UserPolicy, new: UserPolicy) -> Tuple[List[Dict[str, Any]], bool]:
    """Changes between two policies and whether any of them loosens."""
    changes: List[Dict[str, Any]] = []
    loosening = False
    order = {"deny": 0, "ask": 1, "default": 1, "allow": 2}
    if old.profile != new.profile:
        changes.append({"capability": "(profile)", "from": old.profile, "to": new.profile})
        if PROFILES.index(new.profile) > PROFILES.index(old.profile):
            loosening = True
    for cap in sorted(set(old.entries) | set(new.entries)):
        a, b = old.entries.get(cap), new.entries.get(cap)
        if a == b:
            continue
        da, db = effective_decision(old, cap), effective_decision(new, cap)
        changes.append({"capability": cap, "label": CATALOGUE.get(cap, {}).get("label", cap),
                        "from": _describe(a), "to": _describe(b)})
        if order[db] > order[da]:
            loosening = True
        elif db == "allow" and da == "allow" and _loosens(a, b):
            loosening = True
    return changes, loosening


def _describe(entry: Optional[Dict[str, Any]]) -> str:
    if not entry:
        return "default"
    text = entry["decision"]
    for k in SCOPE_KINDS:
        if entry.get(k):
            text += f" ({k}: {', '.join(entry[k])})"
    if entry.get("max_risk"):
        text += f" up to {entry['max_risk']} risk"
    return text


def _loosens(old: Dict[str, Any], new: Dict[str, Any]) -> bool:
    """Both Allow: does `new` permit anything `old` didn't (a wider scope,
    no scope at all, or a higher risk ceiling)?"""
    old_scoped = any(old.get(k) for k in SCOPE_KINDS) or old.get("scope_required")
    new_scoped = any(new.get(k) for k in SCOPE_KINDS) or new.get("scope_required")
    if old_scoped and not new_scoped:
        return True
    for k in SCOPE_KINDS:
        if not set(new.get(k) or []) <= set(old.get(k) or []):
            return True
    return _RISK_RANK.get(new.get("max_risk") or "high", 3) > _RISK_RANK.get(old.get("max_risk") or "high", 3)
