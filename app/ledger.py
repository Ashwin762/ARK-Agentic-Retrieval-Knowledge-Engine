"""
R1 Ledger (docs/proposal_rewind.md section 2): a timeline of what ARK did,
joining the hash-chained audit log (app.activity_log: enumerated fields,
never argument values) with the undo journal (app.undo_journal: paths,
before/after values, inverse, undo state).

Read ONLY by the Settings router (api/settings_api.py, loopback + window
origin for anything that changes state). No agent tool imports this module,
so the agent can't read its own ledger (tests check this structurally).

What a row may contain: tool, capability, risk, decision, how it was
approved, origin, taint, task/conversation ids, result, timestamps, and --
from the protected local journal only -- paths, window rectangles with the
program name, setting values, sizes and short hashes. Never file contents,
never window titles, never other argument values.
"""

from typing import Any, Dict, List, Optional

from app import activity_log, undo_journal

ORIGINS = ("voice", "hotkey", "window", "agent", "settings")
_STATE_NAMES = {1: "normal", 2: "minimized", 3: "maximized", 9: "normal"}


def _undo_state(entry: Optional[Dict[str, Any]], audit_undo_id: Optional[str]) -> str:
    if entry is None:
        return "too old to undo" if audit_undo_id else "not undoable"
    if entry.get("inverse_of"):
        return "redone" if entry.get("redone_at") else "this was an undo"
    if entry.get("undone_at"):
        return "undone"
    return "can undo" if entry.get("inverse") else "not undoable"


def _short(fp: Any) -> Dict[str, Any]:
    if not isinstance(fp, dict):
        return {}
    if fp.get("kind") == "dir":
        return {"entries": fp.get("entries")}
    out = {"size": fp.get("size")}
    if fp.get("head_sha256"):
        out["sha256_first64k"] = str(fp["head_sha256"])[:12]
    return out


def diff(entry: Dict[str, Any]) -> Dict[str, Any]:
    """Before/after for one journal entry, from the journal only."""
    tool = entry.get("tool_name")
    inv = entry.get("inverse") or {}
    args = inv.get("arguments") or {}
    check = entry.get("check") or {}
    if tool in ("move_file", "rename_file"):
        return {"kind": "file", "before": {"path": args.get("destination")},
                "after": {"path": args.get("source"), **_short(check.get("fingerprint"))}}
    if tool in ("create_file", "create_folder", "copy_file", "restore_from_recycle_bin"):
        before = {"in_recycle_bin": True} if tool == "restore_from_recycle_bin" else {"path": None}
        return {"kind": "file", "before": before, "after": {"path": args.get("path"), **_short(check.get("fingerprint"))}}
    if tool == "recycle_file":
        return {"kind": "file", "before": {"path": args.get("original_path")}, "after": {"in_recycle_bin": True}}
    if check.get("kind") == "window":
        placement = args.get("placement") or {}
        window = check.get("window") or {}
        return {"kind": "window", "program": window.get("image"),
                "before": {"rect": placement.get("rect"), "state": _STATE_NAMES.get(placement.get("showCmd"))},
                "after": {"rect": check.get("after_rect"), "state": check.get("after_state")}}
    if check.get("kind") == "window_exists":
        return {"kind": "window", "program": args.get("process_image"),
                "before": {"in_front": args.get("process_image")}, "after": {"in_front": "another window"}}
    if check.get("kind") == "setting":
        before = args.get("mode") if "mode" in args else ("on" if args.get("on") else "off")
        return {"kind": "setting", "setting": check.get("setting"), "before": {"value": before},
                "after": {"value": check.get("after")}}
    return {"kind": "other", "before": {}, "after": {}}


def _journal_row(entry: Dict[str, Any]) -> Dict[str, Any]:
    return {"undo_id": entry.get("undo_id"), "summary": entry.get("summary"),
            "reversible": bool(entry.get("inverse")) and not entry.get("inverse_of"),
            "undo_state": _undo_state(entry, entry.get("undo_id")), "diff": diff(entry),
            "conversation_id": entry.get("conversation_id"), "routine_id": entry.get("routine_id"),
            "rewind_id": entry.get("rewind_id")}


def timeline(since: Optional[float] = None, until: Optional[float] = None, task_id: Optional[str] = None,
             origin: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]:
    """Newest first. Audit rows joined to their journal entry by undo_id;
    journal entries with no audit row (an action run outside the agent
    runtime) are included too, marked source="journal"."""
    journal = {e["undo_id"]: e for e in undo_journal._load() if isinstance(e, dict) and e.get("undo_id")}
    seen = set()
    rows: List[Dict[str, Any]] = []
    for a in activity_log.list_entries(since=since, until=until):
        if a.get("tool_name") == "ark.policy":
            continue
        if task_id and a.get("task_id") != task_id:
            continue
        if origin and a.get("origin") != origin:
            continue
        uid = a.get("undo_id")
        entry = journal.get(uid) if uid else None
        if uid:
            seen.add(uid)
        row = {"id": a.get("id"), "timestamp": a.get("timestamp"), "source": "audit",
               "tool_name": a.get("tool_name"), "capability": a.get("capability"), "risk": a.get("risk_level"),
               "decision": a.get("decision"), "decision_source": a.get("decision_source"),
               "approval_channel": a.get("approval_channel"), "human_decision": a.get("human_decision"),
               "result": a.get("result_status"), "origin": a.get("origin"), "tainted": a.get("tainted"),
               "task_id": a.get("task_id"), "target_kind": a.get("target_kind"),
               "conversation_id": a.get("conversation_id"), "rewind_id": a.get("rewind_id")}
        if entry is not None:
            row.update(_journal_row(entry))
        else:
            row.update({"undo_id": uid, "summary": None, "reversible": False,
                        "undo_state": _undo_state(None, uid), "diff": None})
        rows.append(row)
    for uid, e in journal.items():
        if uid in seen:
            continue
        ts = e.get("created_at")
        if (since is not None and ts < since) or (until is not None and ts > until):
            continue
        if task_id and e.get("task_id") != task_id:
            continue
        if origin and e.get("origin") != origin:
            continue
        rows.append({"id": uid, "timestamp": ts, "source": "journal", "tool_name": e.get("tool_name"),
                     "capability": e.get("capability"), "risk": None, "decision": None, "decision_source": None,
                     "approval_channel": None, "human_decision": None, "result": "executed",
                     "origin": e.get("origin"), "tainted": None, "task_id": e.get("task_id"),
                     "target_kind": None, **_journal_row(e)})
    rows.sort(key=lambda r: r.get("timestamp") or 0, reverse=True)
    return rows[:max(1, min(int(limit), 2000))]


def status() -> Dict[str, Any]:
    audit = activity_log.verify_chain()
    journal = undo_journal.stats()
    return {
        "audit_chain": audit, "audit_text": _chain_text(audit),
        "journal": journal, "journal_text": _chain_text(journal["chain"]),
    }


def _chain_text(chain: Dict[str, Any]) -> str:
    if chain.get("intact"):
        return "log intact"
    return f"modified at entry {chain.get('broken_at')}"
