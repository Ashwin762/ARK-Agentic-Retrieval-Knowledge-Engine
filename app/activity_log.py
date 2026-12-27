"""
Phase 5 item 3: a local, append-only record of what ARK did -- tool,
capability, risk, the permission decision (ALLOW/ASK/DENY), whether a
human approved or denied an ASK, when it happened, and the result
status. Nothing else.

This module's own function signatures are the real privacy guarantee,
not a promise in a docstring: log_entry() takes only enumerated,
already-safe metadata fields (strings and a timestamp) -- there is no
parameter it could even be called with that accepts a raw email body,
clipboard text, screen capture, or a tool's actual argument values. A
caller cannot leak those into this log without first inventing a new
parameter for them.

Same genre of local JSON store as app.notes_store / app.reminders_store,
with a bounded size cap following vector_store/model_usage.json's own
precedent ([-200:] trimming -- this module uses a larger 2000-entry
window, since activity entries are far smaller per-record than a model
call's own usage stats).
"""

import hashlib
import json
import os
import re
import threading
import time
import uuid
from typing import Dict, List, Optional

# ARK_ACTIVITY_LOG_PATH overrides (the test suite points it at a temp file,
# also for backends it starts as subprocesses).
LOG_PATH = os.getenv("ARK_ACTIVITY_LOG_PATH") or os.path.join("vector_store", "activity_log.json")
MAX_ENTRIES = 2000


def _load() -> List[Dict]:
    if not os.path.exists(LOG_PATH):
        return []
    try:
        with open(LOG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return []
    entries = data.get("entries", [])
    return entries if isinstance(entries, list) else []


def _save(entries: List[Dict]) -> None:
    os.makedirs(os.path.dirname(LOG_PATH) or ".", exist_ok=True)
    with open(LOG_PATH, "w", encoding="utf-8") as f:
        json.dump({"entries": entries}, f, indent=2)


def log_entry(
    *,
    tool_name: str,
    capability: str = "",
    risk_level: str = "",
    decision: str,
    human_decision: Optional[str] = None,
    result_status: str,
    task_id: Optional[str] = None,
) -> Dict:
    """
    Appends one entry. Every argument here is already-safe metadata:
      - tool_name: the tool's registered name (e.g. "gmail_unread_summary")
      - capability: e.g. "email.read"
      - risk_level: e.g. "medium"
      - decision: "allow" | "ask" | "deny" (the permission engine's own decision)
      - human_decision: "approved" | "denied" | None (only set once a human
        resolves an ASK; None for an ALLOW/DENY that never reached a human)
      - result_status: e.g. "executed", "blocked", "cancelled", "failed"
      - task_id: the agent task this happened under, if any

    Never accepts tool arguments, a result's actual content, email/
    clipboard/screen text, or anything else beyond these fields.
    """
    return _append({
        "id": f"act_{uuid.uuid4().hex[:12]}",
        "timestamp": time.time(),
        "tool_name": tool_name,
        "capability": capability,
        "risk_level": risk_level,
        "decision": decision,
        "human_decision": human_decision,
        "result_status": result_status,
        "task_id": task_id,
    })


# ── S1 (docs/proposal_system_control.md section 5.1) ────────────────────
# More enumerated fields, still no argument values. A separate function so
# log_entry()'s exact signature (pinned by tests/test_activity_log.py) stays
# as it was. Every value is checked against a closed set or a strict
# pattern; anything else raises ValueError (callers wrap logging in try).
ORIGINS = ("voice", "hotkey", "window", "agent", "settings")
APPROVAL_CHANNELS = ("click", "voice", "click_unverified", "unspecified", "none")
TARGET_KINDS = ("file", "window", "setting", "process", "site", "none")
POLICY_EVENTS = ("policy_changed", "policy_tampered", "grant_created", "grant_revoked")
_DECISION_SOURCE_RE = re.compile(r"^(default|user_policy|user_policy_error|approval|floor:F[1-9]|grant:grant_[0-9a-f]{12})$")
_ROUTINE_RE = re.compile(r"^routine:[a-z0-9_]{1,40}$")
_UNDO_RE = re.compile(r"^undo_[0-9a-f]{8,32}$")
_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
_REWIND_RE = re.compile(r"^rwd_[0-9a-f]{6,32}$")
_CAPABILITY_RE = re.compile(r"^[a-z_]+(\.[a-z_]+)*$")
_PROFILE_NAMES = ("cautious", "balanced", "power_user")


def _check(value, allowed, name):
    if value is not None and value not in allowed:
        raise ValueError(f"activity log: invalid {name}")
    return value


def log_action(
    *,
    tool_name: str,
    capability: str = "",
    risk_level: str = "",
    decision: str,
    human_decision: Optional[str] = None,
    result_status: str,
    task_id: Optional[str] = None,
    origin: Optional[str] = None,
    decision_source: Optional[str] = None,
    approval_channel: Optional[str] = None,
    tainted: Optional[bool] = None,
    undo_id: Optional[str] = None,
    target_kind: Optional[str] = None,
    conversation_id: Optional[str] = None,
    rewind_id: Optional[str] = None,
) -> Dict:
    """log_entry() plus: where the request came from, which policy layer
    decided, how it was approved, whether the turn was tainted, the undo
    journal ID and the kind of target (never the target itself)."""
    if origin is not None and origin not in ORIGINS and not _ROUTINE_RE.match(str(origin)):
        raise ValueError("activity log: invalid origin")
    if decision_source is not None and not _DECISION_SOURCE_RE.match(str(decision_source)):
        raise ValueError("activity log: invalid decision_source")
    _check(approval_channel, APPROVAL_CHANNELS, "approval_channel")
    _check(target_kind, TARGET_KINDS, "target_kind")
    if tainted is not None and not isinstance(tainted, bool):
        raise ValueError("activity log: invalid tainted")
    if undo_id is not None and not _UNDO_RE.match(str(undo_id)):
        raise ValueError("activity log: invalid undo_id")
    # R3: ids only -- never content
    if conversation_id is not None and not _ID_RE.match(str(conversation_id)):
        raise ValueError("activity log: invalid conversation_id")
    if rewind_id is not None and not _REWIND_RE.match(str(rewind_id)):
        raise ValueError("activity log: invalid rewind_id")
    return _append({
        "id": f"act_{uuid.uuid4().hex[:12]}",
        "timestamp": time.time(),
        "tool_name": tool_name,
        "capability": capability,
        "risk_level": risk_level,
        "decision": decision,
        "human_decision": human_decision,
        "result_status": result_status,
        "task_id": task_id,
        "origin": origin,
        "decision_source": decision_source,
        "approval_channel": approval_channel,
        "tainted": tainted,
        "undo_id": undo_id,
        "target_kind": target_kind,
        "conversation_id": conversation_id,
        "rewind_id": rewind_id,
    })


def log_policy_event(*, event: str, profile: str, capabilities: List[str], approval_channel: str) -> Dict:
    """A change to the permission policy or grants: which capabilities
    changed (names only, never folder/app/site scopes), the profile, and
    how it was confirmed."""
    _check(event, POLICY_EVENTS, "event")
    _check(profile, _PROFILE_NAMES, "profile")
    _check(approval_channel, APPROVAL_CHANNELS, "approval_channel")
    if not isinstance(capabilities, list) or not all(
            isinstance(c, str) and (_CAPABILITY_RE.match(c) or c == "(profile)") for c in capabilities):
        raise ValueError("activity log: invalid capabilities")
    return _append({
        "id": f"act_{uuid.uuid4().hex[:12]}",
        "timestamp": time.time(),
        "tool_name": "ark.policy",
        "capability": "",
        "risk_level": "",
        "decision": "",
        "human_decision": None,
        "result_status": event,
        "task_id": None,
        "event": event,
        "profile": profile,
        "changed_capabilities": sorted(set(capabilities)),
        "approval_channel": approval_channel,
    })


# ── hash chain ──────────────────────────────────────────────────────────
_append_lock = threading.Lock()


def _entry_hash(prev_hash: str, entry: Dict) -> str:
    body = {k: v for k, v in entry.items() if k not in ("hash", "prev_hash")}
    data = prev_hash + json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(data.encode("ascii")).hexdigest()


def _append(entry: Dict) -> Dict:
    """Appends with prev_hash/hash so any later edit, insertion or deletion
    inside the retained window shows up in verify_chain()."""
    with _append_lock:
        entries = _load()
        prev = ""
        for previous in reversed(entries):
            if isinstance(previous, dict) and isinstance(previous.get("hash"), str):
                prev = previous["hash"]
                break
        entry["prev_hash"] = prev
        entry["hash"] = _entry_hash(prev, entry)
        entries.append(entry)
        entries = entries[-MAX_ENTRIES:]
        _save(entries)
        return entry


def verify_chain() -> Dict:
    """{"intact": bool, "entries": n, "checked": n, "broken_at": index|None}.
    Entries written before S1 have no hash and are skipped while they come
    first; the oldest retained hashed entry's prev_hash isn't checked
    (older entries may have been trimmed by the size cap)."""
    entries = _load()
    prev = None
    checked = 0
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            return {"intact": False, "entries": len(entries), "checked": checked, "broken_at": i}
        h = entry.get("hash")
        if h is None:
            if prev is None:
                continue  # legacy entries before the chain started
            return {"intact": False, "entries": len(entries), "checked": checked, "broken_at": i}
        if prev is not None and entry.get("prev_hash") != prev:
            return {"intact": False, "entries": len(entries), "checked": checked, "broken_at": i}
        if _entry_hash(entry.get("prev_hash") or "", entry) != h:
            return {"intact": False, "entries": len(entries), "checked": checked, "broken_at": i}
        prev = h
        checked += 1
    return {"intact": True, "entries": len(entries), "checked": checked, "broken_at": None}


def list_entries(
    tool_name: Optional[str] = None,
    decision: Optional[str] = None,
    result_status: Optional[str] = None,
    since: Optional[float] = None,
    until: Optional[float] = None,
    limit: Optional[int] = None,
) -> List[Dict]:
    """Returns entries newest-first, with optional filters. since/until
    are unix timestamps (inclusive)."""
    entries = _load()
    results = []
    for entry in entries:
        if tool_name and entry.get("tool_name") != tool_name:
            continue
        if decision and entry.get("decision") != decision:
            continue
        if result_status and entry.get("result_status") != result_status:
            continue
        if since is not None and entry.get("timestamp", 0) < since:
            continue
        if until is not None and entry.get("timestamp", 0) > until:
            continue
        results.append(entry)
    results.reverse()
    if limit is not None and limit > 0:
        return results[:limit]
    return results


def clear_log() -> None:
    """The one destructive operation here -- deletes every entry. The
    caller (the Settings/Activity Log endpoint) is responsible for
    requiring an explicit human confirmation before calling this."""
    _save([])
