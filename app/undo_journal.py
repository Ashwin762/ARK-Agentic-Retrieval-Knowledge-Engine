"""
Undo journal (docs/proposal_system_control.md section 5.2).

Who writes it: ONLY the Execution Boundary. A reversible tool returns
"_undo" in its output -- the inverse tool call that would put things back,
plus what must still be true for that to be safe -- and the boundary records
it here after the tool succeeded (record()). Tools never write the journal.

How undo works: undo_action (assistant.undo, LOW) only LOOKS UP the newest
action that can be undone, checks nothing changed since (files: size, mtime
and SHA-256 of the first 64 KB; windows: same process and position;
settings: same value), and returns the inverse call. The agent runtime then
runs that inverse as its OWN step through the Execution Boundary, with the
full permission check of the inverse action (and its own approval when it
needs one). When the inverse runs, its journal entry is linked to the
original (inverse_of), the original is marked undone.

  newest first: "undo" takes the newest action not yet undone (undo entries
                themselves are skipped, so repeated undos walk back in time)
  one redo:     "redo" re-runs the newest undo's inverse, once per undo

Stored in %USERPROFILE%\\.ark\\undo.json (ARK_UNDO_JOURNAL overrides; ~/.ark
is off-limits to every agent tool, floor rule F6), removed by Clear all data,
never in diagnostics. No file contents or window titles: paths, ids, sizes
and hashes only.

R1 (docs/proposal_rewind.md section 2):
  * every entry records task_id, origin, routine_id, conversation_id (None
    when unknown; entries written before R1 are migrated with None);
  * retention is a setting: default 14 days, 1-90 (app_settings), plus a
    size cap of 5,000 entries and 20 MB, oldest trimmed first;
  * a hash chain over each entry's fixed fields (prev_hash/hash), so an
    edited journal shows up in verify_chain(). The undone/redone/pending
    bookkeeping changes over time and isn't part of the hash.
"""

import hashlib
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

MAX_ENTRIES = 5000
MAX_BYTES = 20 * 1024 * 1024
DEFAULT_RETENTION_DAYS = 14
RETENTION_RANGE = (1, 90)
PENDING_SECONDS = 15 * 60
META_FIELDS = ("task_id", "origin", "routine_id", "conversation_id")
_HASHED_FIELDS = ("undo_id", "tool_name", "capability", "summary", "inverse", "check", "created_at") + META_FIELDS
_OPTIONAL_HASHED_FIELDS = ("rewind_id",)   # R2: inverses run by a rewind
_lock = threading.Lock()
_CHECKERS: Dict[str, Callable[[Dict[str, Any]], Optional[str]]] = {}


class UndoRefused(Exception):
    pass


def journal_path() -> Path:
    override = os.getenv("ARK_UNDO_JOURNAL")
    return Path(override) if override else Path.home() / ".ark" / "undo.json"


def _load() -> List[Dict[str, Any]]:
    try:
        data = json.loads(journal_path().read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save(entries: List[Dict[str, Any]]) -> None:
    path = journal_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(entries, indent=1)
    while len(text.encode("utf-8")) > MAX_BYTES and entries:   # size cap: drop the oldest
        entries = entries[max(1, len(entries) // 10):]
        text = json.dumps(entries, indent=1)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def retention_days() -> int:
    try:
        from app.app_settings import get_undo_retention_days
        return get_undo_retention_days()
    except Exception:
        return DEFAULT_RETENTION_DAYS


def _prune(entries: List[Dict[str, Any]], now: float) -> List[Dict[str, Any]]:
    max_age = retention_days() * 24 * 3600
    kept = [e for e in entries if isinstance(e, dict) and now - float(e.get("created_at") or 0) <= max_age]
    return kept[-MAX_ENTRIES:]


def _entry_hash(prev: str, entry: Dict[str, Any]) -> str:
    body = {k: entry.get(k) for k in _HASHED_FIELDS}
    for k in _OPTIONAL_HASHED_FIELDS:       # only when present, so older entries keep their hashes
        if k in entry:
            body[k] = entry[k]
    data = prev + json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)
    return hashlib.sha256(data.encode("ascii")).hexdigest()


def verify_chain() -> Dict[str, Any]:
    """{"intact", "entries", "checked", "broken_at"} like activity_log.verify_chain().
    Entries from before R1 (no hash) are skipped while they come first."""
    entries = _load()
    prev = None
    checked = 0
    for i, e in enumerate(entries):
        h = e.get("hash") if isinstance(e, dict) else None
        if h is None:
            if prev is None:
                continue
            return {"intact": False, "entries": len(entries), "checked": checked, "broken_at": i}
        if prev is not None and e.get("prev_hash") != prev:
            return {"intact": False, "entries": len(entries), "checked": checked, "broken_at": i}
        if _entry_hash(e.get("prev_hash") or "", e) != h:
            return {"intact": False, "entries": len(entries), "checked": checked, "broken_at": i}
        prev = h
        checked += 1
    return {"intact": True, "entries": len(entries), "checked": checked, "broken_at": None}


def migrate() -> Dict[str, Any]:
    """Adds the R1 fields (None) to older entries and applies the current
    retention. Hashes of already-hashed entries are untouched."""
    with _lock:
        entries = _load()
        changed = False
        for e in entries:
            for field in META_FIELDS:
                if isinstance(e, dict) and field not in e:
                    e[field] = None
                    changed = True
        pruned = _prune(entries, time.time())
        if changed or len(pruned) != len(entries):
            _save(pruned)
        return {"migrated": changed, "dropped": len(entries) - len(pruned)}


def stats() -> Dict[str, Any]:
    entries = _load()
    path = journal_path()
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    oldest = min((e.get("created_at") for e in entries if isinstance(e, dict) and e.get("created_at")), default=None)
    return {"entries": len(entries), "bytes": size, "oldest": oldest, "retention_days": retention_days(),
            "max_entries": MAX_ENTRIES, "max_bytes": MAX_BYTES, "chain": verify_chain()}


def signature(tool_name: str, arguments: Dict[str, Any]) -> str:
    body = json.dumps({"tool": tool_name, "arguments": arguments or {}}, sort_keys=True, default=str)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def register_check(kind: str, fn: Callable[[Dict[str, Any]], Optional[str]]) -> None:
    """fn(check) -> None if it's still safe to undo, else the reason."""
    _CHECKERS[kind] = fn


# ── the Execution Boundary's side ───────────────────────────────────────
def record(tool_name: str, capability: str, arguments: Dict[str, Any], undo: Dict[str, Any],
           meta: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Called by the Execution Boundary after a tool succeeded with "_undo"
    in its output. `meta` carries task_id / origin / routine_id /
    conversation_id. Returns the new entry's undo_id."""
    if not isinstance(undo, dict):
        return None
    inverse = undo.get("inverse")
    if inverse is not None and (not isinstance(inverse, dict) or not isinstance(inverse.get("tool_name"), str)):
        return None
    now = time.time()
    undo_id = f"undo_{secrets.token_hex(8)}"
    sig = signature(tool_name, arguments)
    with _lock:
        entries = _prune(_load(), now)
        meta = meta or {}
        entry = {"undo_id": undo_id, "tool_name": tool_name, "capability": capability,
                 "summary": str(undo.get("summary") or tool_name)[:200], "inverse": inverse,
                 "check": undo.get("check") or {"kind": "none"}, "created_at": now,
                 "undone_at": None, "inverse_of": None, "redo_of": None, "redone_at": None}
        for field in META_FIELDS:
            value = meta.get(field)
            entry[field] = str(value)[:80] if value is not None else None
        if meta.get("rewind_id"):
            entry["rewind_id"] = str(meta["rewind_id"])[:40]
        # Is this call the inverse an earlier undo/redo asked for?
        for e in reversed(entries):
            pending = e.get("pending")
            if pending and pending.get("signature") == sig and now - pending.get("at", 0) <= PENDING_SECONDS:
                if pending.get("mode") == "redo":
                    e["redone_at"] = now
                    entry["redo_of"] = e["undo_id"]
                else:
                    e["undone_at"] = now
                    entry["inverse_of"] = e["undo_id"]
                e["pending"] = None
                break
        prev = next((e["hash"] for e in reversed(entries) if isinstance(e, dict) and e.get("hash")), "")
        entry["prev_hash"] = prev
        entry["hash"] = _entry_hash(prev, entry)
        entries.append(entry)
        _save(entries[-MAX_ENTRIES:])
    return undo_id


# ── undo_action's side ──────────────────────────────────────────────────
def get(undo_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    entries = _load()
    if undo_id:
        return next((e for e in entries if e.get("undo_id") == undo_id), None)
    return _pick(entries, "undo")


def _pick(entries: List[Dict[str, Any]], mode: str) -> Optional[Dict[str, Any]]:
    for e in reversed(entries):
        if not e.get("inverse"):
            continue
        if mode == "undo" and not e.get("undone_at") and not e.get("inverse_of"):
            return e
        if mode == "redo" and e.get("inverse_of") and not e.get("redone_at"):
            return e
    return None


def prepare(undo_id: Optional[str] = None, mode: str = "undo") -> Dict[str, Any]:
    """Find what to reverse, check nothing changed since, remember the
    inverse we're about to run, and return it. Raises UndoRefused."""
    if mode not in ("undo", "redo"):
        raise UndoRefused("mode must be undo or redo.")
    with _lock:
        entries = _load()
        if undo_id:
            entry = next((e for e in entries if e.get("undo_id") == undo_id), None)
        else:
            entry = _pick(entries, mode)
        if entry is None:
            raise UndoRefused("There's nothing of mine to redo." if mode == "redo" else "There's nothing of mine to undo.")
        if mode == "undo" and (entry.get("undone_at") or entry.get("inverse_of")):
            raise UndoRefused("That was already undone.")
        if mode == "redo" and (not entry.get("inverse_of") or entry.get("redone_at")):
            raise UndoRefused("That can't be redone (only one redo per undo).")
        if not entry.get("inverse"):
            raise UndoRefused("That action can't be undone.")
        check = entry.get("check") or {"kind": "none"}
        checker = _CHECKERS.get(check.get("kind"))
        if check.get("kind") != "none":
            if checker is None:
                raise UndoRefused("I can't check that action any more, so I won't undo it.")
            problem = checker(check)
            if problem:
                raise UndoRefused(f"I didn't undo it: {problem}.")
        inverse = entry["inverse"]
        entry["pending"] = {"signature": signature(inverse["tool_name"], inverse.get("arguments") or {}),
                            "mode": mode, "at": time.time()}
        _save(entries)
    verb = "Redoing" if mode == "redo" else "Undoing"
    return {"message": f"{verb}: {entry.get('summary')}.", "undo_of": entry["undo_id"], "mode": mode,
            "inverse": {"tool_name": inverse["tool_name"], "arguments": inverse.get("arguments") or {}}}


register_check("none", lambda check: None)
