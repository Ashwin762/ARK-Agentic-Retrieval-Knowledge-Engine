"""
R2 Rewind (docs/proposal_rewind.md section 3): undo many of ARK's actions at
once -- everything since a time, everything from one request, everything in
one conversation -- newest first, with change detection and a dependency
rule, and an honest per-action report.

Planning is code, not the LLM:
  * select undo-journal entries in scope that can still be undone;
  * newest first; each one's change check (app.undo_journal checks: file
    fingerprint, window identity/position, setting value);
  * dependency rule: if a target changed after ARK's action, that item is
    skipped AND every older ARK action on the same target (same path or a
    path inside it, same window, same setting) is skipped too;
  * actions in scope that can't be undone are listed by name.

Who can start one: only the user -- a local intent on their own words
(voice or typed) or the ledger in the Settings window. plan_rewind and
run_rewind are hidden from the LLM planner (agent_runtime.PLANNER_HIDDEN_TOOLS).
run_rewind is CRITICAL, so confirming always needs an on-screen click
(floor rules F3/F4); a spoken yes is refused.

Running it: the confirmed run_rewind creates one approval per inverse step
that needs one, each bound to that step's exact hash, with the channel of
the user's confirmation; each inverse then runs as its own call through
the Execution Boundary with the FULL permission check of the inverse action.
Items are re-checked just before their inverse runs; after it runs, the
result is verified against the state recorded before ARK's action ("wrong
restore" is its own category and must never happen).

While a rewind runs, every other agent action waits (wait_if_rewinding(),
called by the Execution Boundary); the assistant says "Rewinding, one
moment".
"""

import asyncio
import contextvars
import ntpath
import os
import secrets
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from app import undo_journal

RESULTS = ("restored", "skipped-changed", "skipped-dependent", "irreversible", "failed", "wrong-restore")
PLAN_TTL_SECONDS = 15 * 60
WAIT_SECONDS = 300.0

# Tools that only read or look things up: never "irreversible".
READ_ONLY_TOOLS = frozenset({
    "read_file", "list_windows", "get_device_status", "list_window_controls", "list_open_applications",
    "list_sandbox_files", "search_file_names", "search_file_contents", "search_watched_folders", "search_web",
    "get_time", "get_date", "ask_document", "discover_and_answer", "transcribe_and_answer_audio",
    "discover_and_answer_audio", "analyze_codebase", "ask_about_screen", "read_clipboard", "calendar_today",
    "calendar_upcoming", "gmail_unread_summary", "browser_read_page", "browser_discover", "list_notes",
    "list_reminders", "undo_action", "plan_rewind", "run_rewind", "read_unrestricted_file",
    "approve_plan", "approve_plan_click",   # R3: the plan card itself changes nothing
})


class RewindUnavailable(Exception):
    pass


# ── configuration (set by api.main; tests set their own) ────────────────
_boundary = None
_approvals = None


def configure(boundary, approval_manager) -> None:
    global _boundary, _approvals
    _boundary = boundary
    _approvals = approval_manager


# ── the lock ────────────────────────────────────────────────────────────
_cond = threading.Condition()
_active: Dict[str, Any] = {"rewind_id": None, "since": None}
CURRENT_REWIND: "contextvars.ContextVar[Optional[str]]" = contextvars.ContextVar("ark_current_rewind", default=None)


def active() -> Optional[str]:
    with _cond:
        return _active["rewind_id"]


def wait_if_rewinding(timeout: float = WAIT_SECONDS) -> bool:
    """Called by the Execution Boundary before every tool call. Calls made by
    the rewind itself pass straight through; everything else waits until the
    rewind is done. Returns False if it timed out (the call proceeds then)."""
    if CURRENT_REWIND.get():
        return True
    deadline = time.monotonic() + timeout
    with _cond:
        while _active["rewind_id"] is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            _cond.wait(left)
    return True


async def wait_if_rewinding_async(timeout: float = WAIT_SECONDS, poll: float = 0.05) -> bool:
    """The async twin of wait_if_rewinding(): yields to the event loop while
    it waits, so other coroutines keep running (R3 fix)."""
    if CURRENT_REWIND.get():
        return True
    deadline = time.monotonic() + timeout
    while active() is not None:
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(poll)
    return True


# ── targets and the dependency rule ─────────────────────────────────────
def _norm(p: str) -> str:
    return ntpath.normcase(ntpath.normpath(p)) if isinstance(p, str) and p else ""


def targets(entry: Dict[str, Any]) -> List[Tuple[str, str]]:
    inv = entry.get("inverse") or {}
    args = inv.get("arguments") or {}
    check = entry.get("check") or {}
    out = []
    for key in ("source", "destination", "path", "original_path"):
        if isinstance(args.get(key), str):
            out.append(("path", _norm(args[key])))
    if check.get("kind") == "file" and isinstance(check.get("path"), str):
        out.append(("path", _norm(check["path"])))
    if check.get("kind") == "window":
        out.append(("window", str((check.get("window") or {}).get("hwnd"))))
    if check.get("kind") == "window_exists" or entry.get("tool_name") == "focus_window":
        out.append(("focus", "foreground"))
    if check.get("kind") == "setting":
        out.append(("setting", str(check.get("setting"))))
    return sorted(set(out))


def related(a: Tuple[str, str], b: Tuple[str, str]) -> bool:
    if a[0] != b[0]:
        return False
    if a[0] != "path":
        return a[1] == b[1]
    x, y = a[1].rstrip("\\"), b[1].rstrip("\\")
    return x == y or x.startswith(y + "\\") or y.startswith(x + "\\")


def _touches(tg: List[Tuple[str, str]], blocked: List[Tuple[str, str]]) -> bool:
    return any(related(t, b) for t in tg for b in blocked)


# ── selection ───────────────────────────────────────────────────────────
def select(selector: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Journal entries in scope that can still be undone, newest first,
    plus a description of the scope. Raises RewindUnavailable."""
    scope = selector.get("scope")
    entries = [e for e in undo_journal._load() if isinstance(e, dict) and e.get("undo_id")]
    by_id = {e["undo_id"]: e for e in entries}
    if scope == "routine":
        # demo automation: "undo the Sort PDFs automation" = its latest run (journal routine_id)
        from app import automations
        name = str(selector.get("routine_name") or "").strip()
        auto = next((a for a in automations.load()[0] if a["name"].casefold() == name.casefold()), None)
        if auto is None:
            raise RewindUnavailable(f"There's no automation called \u2018{name}\u2019, so I didn't plan a rewind."
                                    if name else "Say which automation to rewind.")
        runs = [e for e in entries if e.get("routine_id") == auto["id"] and e.get("task_id")
                and not e.get("inverse_of") and not e.get("rewind_id")]
        if not runs:
            raise RewindUnavailable(f"The automation \u2018{auto['name']}\u2019 hasn't changed anything I could undo.")
        latest = max(runs, key=lambda e: e.get("created_at") or 0)["task_id"]
        selector = {"scope": "request", "task_id": latest}
        scope = "request"
    if scope == "since":
        since = float(selector["since"])
        chosen = [e for e in entries if float(e.get("created_at") or 0) >= since]
        what = {"scope": "since", "since": since}
    elif scope == "request":
        task_id = selector.get("task_id") or _latest_task(entries)
        if not task_id:
            raise RewindUnavailable("I haven't changed anything I could undo yet.")
        chosen = [e for e in entries if e.get("task_id") == task_id]
        what = {"scope": "request", "task_id": task_id}
    elif scope == "conversation":
        conv = selector.get("conversation_id")
        if not conv:
            raise RewindUnavailable("I don't know which conversation you mean, so I didn't plan a rewind.")
        chosen = [e for e in entries if e.get("conversation_id") == conv]
        what = {"scope": "conversation", "conversation_id": conv}
    elif scope == "redo":
        rid = selector.get("rewind_id") or _latest_rewind(entries)
        if not rid:
            raise RewindUnavailable("There's no rewind to redo.")
        chosen = [e for e in entries if e.get("rewind_id") == rid and e.get("inverse_of") and not e.get("redone_at")]
        if not chosen:
            raise RewindUnavailable("That rewind was already redone (one redo per rewind).")
        what = {"scope": "redo", "rewind_id": rid}
        return sorted(chosen, key=lambda e: e.get("created_at") or 0, reverse=True), what
    else:
        raise RewindUnavailable("Say what to rewind: since a time, that request, or this conversation.")
    in_scope = {e["undo_id"] for e in chosen}
    live = []
    for e in chosen:
        if not e.get("inverse") or e.get("undone_at") or e.get("redone_at"):
            continue
        if e.get("inverse_of") and e["inverse_of"] in in_scope:
            continue                                    # an undo of something also in scope: they cancel out
        if e.get("inverse_of") and e.get("inverse_of") not in by_id:
            continue
        live.append(e)
    return sorted(live, key=lambda e: e.get("created_at") or 0, reverse=True), what


def _latest_task(entries: List[Dict[str, Any]]) -> Optional[str]:
    for e in sorted(entries, key=lambda x: x.get("created_at") or 0, reverse=True):
        if e.get("task_id") and not e.get("inverse_of") and not e.get("rewind_id"):
            return e["task_id"]
    return None


def _latest_rewind(entries: List[Dict[str, Any]]) -> Optional[str]:
    for e in sorted(entries, key=lambda x: x.get("created_at") or 0, reverse=True):
        if e.get("rewind_id"):
            return e["rewind_id"]
    return None


# Display only: how the rewind card names a step it can't undo.
_CANNOT_UNDO_TEXT = {"launch_known_application": "Opened an app (rewind won't close it)"}


def _irreversible_in_scope(what: Dict[str, Any]) -> List[Dict[str, Any]]:
    from app import activity_log
    out = []
    since = what.get("since")
    for a in activity_log.list_entries(since=since):
        if a.get("result_status") != "executed" or a.get("undo_id") or a.get("tool_name") in READ_ONLY_TOOLS:
            continue
        if a.get("tool_name") == "ark.policy":
            continue
        if what["scope"] == "request" and a.get("task_id") != what.get("task_id"):
            continue
        if what["scope"] == "conversation" and a.get("conversation_id") != what.get("conversation_id"):
            continue  # R3: the activity log records the conversation id (id only)
        if what["scope"] == "redo":
            continue
        out.append({"tool_name": a["tool_name"], "at": a.get("timestamp")})
    return out


# ── planning (prediction; verified again at run time) ───────────────────
_plans: Dict[str, Dict[str, Any]] = {}
_plans_lock = threading.Lock()


def _check(entry: Dict[str, Any]) -> Optional[str]:
    check = entry.get("check") or {"kind": "none"}
    if check.get("kind") == "none":
        return None
    fn = undo_journal._CHECKERS.get(check.get("kind"))
    if fn is None:
        return "I can't check it any more"
    return fn(check)


def build_plan(selector: Dict[str, Any]) -> Dict[str, Any]:
    _ensure_checks()
    entries, what = select(selector)
    blocked: List[Tuple[str, str]] = []
    pending: List[Tuple[str, str]] = []
    items = []
    for e in entries:
        tg = targets(e)
        item = {"undo_id": e["undo_id"], "tool_name": e["tool_name"], "summary": e.get("summary"),
                "inverse_tool": (e.get("inverse") or {}).get("tool_name")}
        if _touches(tg, blocked):
            item.update(predicted="skipped-dependent", reason="an earlier change on the same item was changed since")
            blocked.extend(tg)
        elif _touches(tg, pending):
            item.update(predicted="restored", reason=None)   # a newer restore puts its state back first
            pending.extend(tg)
        else:
            problem = _check(e)
            if problem:
                item.update(predicted="skipped-changed", reason=problem)
                blocked.extend(tg)
            else:
                item.update(predicted="restored", reason=None)
                pending.extend(tg)
        items.append(item)
    origin = selector.get("origin") if selector.get("origin") in ("voice", "hotkey", "window") else "window"
    plan = {"plan_id": f"rw_{secrets.token_hex(8)}", "created_at": time.time(), "what": what, "items": items,
            "origin": origin,
            "irreversible": _irreversible_in_scope(what) if what["scope"] != "redo" else []}
    with _plans_lock:
        now = time.time()
        for pid in [p for p, v in _plans.items() if now - v["created_at"] > PLAN_TTL_SECONDS]:
            del _plans[pid]
        _plans[plan["plan_id"]] = plan
    return plan


_RISK_ORDER = ("low", "medium", "high", "critical")


def inverse_max_risk(plan_id: Any) -> Optional[str]:
    """The highest risk of the inverse steps a pending rewind would run (each
    tool's own rating), for the card's wording only. None if the plan or a
    tool isn't known; the card then keeps the run_rewind rating."""
    with _plans_lock:
        plan = _plans.get(plan_id) if isinstance(plan_id, str) else None
    if not plan or _boundary is None:
        return None
    best = -1
    for item in plan["items"]:
        if item.get("predicted") != "restored":
            continue
        try:
            risk = _boundary.registry.get(item["inverse_tool"]).definition.risk_level.value
        except Exception:
            return None
        if risk not in _RISK_ORDER:
            return None
        best = max(best, _RISK_ORDER.index(risk))
    return _RISK_ORDER[best] if best >= 0 else None


def card(plan: Dict[str, Any]) -> Dict[str, Any]:
    """What the confirmation card shows (and the run_rewind arguments, so the
    approval is bound to exactly this list)."""
    return {
        "plan_id": plan["plan_id"],
        "restore": [i["summary"] for i in plan["items"] if i["predicted"] == "restored"],
        "skip": [f"{i['summary']} ({i['reason']})" for i in plan["items"] if i["predicted"] != "restored"],
        "cannot_undo": [_CANNOT_UNDO_TEXT.get(i["tool_name"], i["tool_name"].replace("_", " "))
                        for i in plan["irreversible"]],
    }


def spoken_summary(plan: Dict[str, Any]) -> str:
    c = card(plan)
    n = len(c["restore"])
    if not n:
        return "There's nothing I can put back" + (f"; {len(c['skip'])} things changed since." if c["skip"] else ".")
    text = f"I can put back {n} thing{'s' if n != 1 else ''}"
    if c["skip"]:
        text += f", and {len(c['skip'])} changed since"
    if c["cannot_undo"]:
        text += f"; {len(c['cannot_undo'])} can't be undone"
    return text + ". Please confirm on screen."


def get_plan(plan_id: str) -> Optional[Dict[str, Any]]:
    with _plans_lock:
        return _plans.get(plan_id)


# ── running it ──────────────────────────────────────────────────────────
def _ensure_checks() -> None:
    for module in ("app.file_ops", "app.windows_control", "app.system_settings", "app.system_skills"):
        try:
            __import__(module)
        except Exception:
            pass


def _confirming_channel(plan_id: str) -> str:
    """How the user confirmed run_rewind for this plan: the channel recorded
    on its (consumed) approval. The inner approvals carry the same one."""
    if _approvals is None:
        return "unspecified"
    for req in reversed(_approvals.list_requests()):
        if req.tool_name == "run_rewind" and (req.arguments or {}).get("plan_id") == plan_id \
                and req.status.value in ("approved", "consumed"):
            return req.channel or "unspecified"
    return "unspecified"


def _verify(entry: Dict[str, Any], result) -> Optional[str]:
    """After an inverse ran: is the target exactly as it was before ARK's
    action? None if so, else what's wrong (a "wrong restore")."""
    tool = (entry.get("inverse") or {}).get("tool_name")
    args = (entry.get("inverse") or {}).get("arguments") or {}
    check = entry.get("check") or {}
    try:
        if tool == "move_file":
            dest = args.get("destination")
            if not os.path.exists(dest):
                return f"{dest} isn't there after the restore"
            from app.file_ops import fingerprint
            if fingerprint(dest) != check.get("fingerprint"):
                return f"{dest} isn't the same as before"
        elif tool == "recycle_file":
            if os.path.exists(args.get("path")):
                return f"{args.get('path')} is still there"
        elif tool == "restore_from_recycle_bin":
            restored = (result.output or {}).get("path") if isinstance(result.output, dict) else None
            if not restored or _norm(restored) != _norm(args.get("original_path")):
                return f"restored to {restored}, not to {args.get('original_path')}"
            expected = check.get("fingerprint")
            if expected:
                from app.file_ops import fingerprint
                if fingerprint(restored) != expected:
                    return f"{restored} isn't the same as before"
        elif tool == "restore_window_placement":
            from app import windows_control as wc
            want = (args.get("placement") or {}).get("rect")
            with wc._physical_pixels():
                got = wc._rect(args.get("window_id"))
            if want and not all(abs(x - y) <= 3 for x, y in zip(got, want)):
                return f"the window is at {got}, not {want}"
        elif check.get("kind") == "setting":
            from app import system_settings
            want = args.get("mode") if "mode" in args else ("on" if args.get("on") else "off")
            got = system_settings._READERS[check["setting"]]()
            if got != want:
                return f"{check['setting']} is {got}, not {want}"
    except Exception as e:  # a failed verification is reported, never ignored
        return f"couldn't verify ({type(e).__name__})"
    return None


def run(plan_id: str, task_id: str, origin: str = "window") -> Dict[str, Any]:
    """Executes a confirmed plan. Called only by the run_rewind tool, which
    the Execution Boundary has already approved (CRITICAL: a click)."""
    if _boundary is None or _approvals is None:
        raise RewindUnavailable("Rewind isn't set up in this process.")
    plan = get_plan(plan_id)
    if plan is None:
        raise RewindUnavailable("That rewind plan expired; ask again.")
    _ensure_checks()
    channel = _confirming_channel(plan_id)
    rewind_id = f"rwd_{secrets.token_hex(6)}"
    entries = {e["undo_id"]: e for e in undo_journal._load() if isinstance(e, dict) and e.get("undo_id")}
    mode = "redo" if plan["what"]["scope"] == "redo" else "undo"
    with _cond:
        if _active["rewind_id"] is not None:
            raise RewindUnavailable("Another rewind is already running.")
        _active.update(rewind_id=rewind_id, since=time.time())
    token = CURRENT_REWIND.set(rewind_id)
    results: List[Dict[str, Any]] = []
    blocked: List[Tuple[str, str]] = []
    try:
        for item in plan["items"]:
            entry = entries.get(item["undo_id"])
            row = {"undo_id": item["undo_id"], "summary": item["summary"]}
            if entry is None:
                results.append({**row, "result": "failed", "reason": "too old: no longer in the undo history"})
                continue
            tg = targets(entry)
            if _touches(tg, blocked):
                results.append({**row, "result": "skipped-dependent",
                                "reason": "an earlier change on the same item was changed since"})
                blocked.extend(tg)
                continue
            # an entry that is itself an undo (of something before the rewind's
            # start) is put back by re-running the original: that's "redo" mode
            entry_mode = "redo" if (mode == "redo" or entry.get("inverse_of")) else "undo"
            try:
                prepared = undo_journal.prepare(item["undo_id"], entry_mode)
            except undo_journal.UndoRefused as e:
                results.append({**row, "result": "skipped-changed", "reason": str(e)})
                blocked.extend(tg)
                continue
            inverse = prepared["inverse"]
            context = {"task_id": task_id, "origin": origin, "rewind_id": rewind_id}
            approval_id = _approve_if_needed(inverse, context, channel)
            if approval_id:
                context["approval_id"] = approval_id
            res = _boundary.execute(inverse["tool_name"], inverse["arguments"], context=context)
            _log(inverse["tool_name"], res, task_id, origin, channel if approval_id else None)
            if not res.success:
                reason = (res.error or {}).get("message", "failed")
                results.append({**row, "result": "failed", "reason": reason[:200]})
                blocked.extend(tg)
                continue
            problem = _verify(entry, res)
            if problem:
                results.append({**row, "result": "wrong-restore", "reason": problem})
                blocked.extend(tg)
                continue
            results.append({**row, "result": "restored", "reason": None})
    finally:
        CURRENT_REWIND.reset(token)
        with _cond:
            _active.update(rewind_id=None, since=None)
            _cond.notify_all()
    counts = {k: sum(1 for r in results if r["result"] == k) for k in RESULTS}
    counts["irreversible"] = len(plan["irreversible"])
    return {"rewind_id": rewind_id, "results": results, "irreversible": plan["irreversible"], "counts": counts,
            "message": _report(counts, len(results))}


def _approve_if_needed(inverse: Dict[str, Any], context: Dict[str, Any], channel: str) -> Optional[str]:
    """One approval per inverse step that needs one, bound to that step's
    exact hash, carrying the channel of the user's confirmation."""
    tool = _boundary.registry.get(inverse["tool_name"]).definition
    decision = _boundary.permission_engine.evaluate(tool, inverse["arguments"], context)
    if decision.decision.value != "ask":
        return None
    req = _approvals.create_request(context["task_id"], inverse["tool_name"], tool.capability,
                                    tool.risk_level.value, inverse["arguments"],
                                    "part of a rewind the user confirmed")
    try:
        _approvals.approve(req.approval_id, reason="rewind confirmed on screen", channel=channel)
    except Exception:
        return None   # e.g. a channel that may not approve this step: it then runs into its own ASK and is reported
    return req.approval_id


def _log(tool_name: str, res, task_id: str, origin: str, channel: Optional[str]) -> None:
    try:
        from app.activity_log import log_action
        perm = res.permission_decision or {}
        log_action(tool_name=tool_name, capability=perm.get("capability", ""), risk_level=perm.get("risk_level", ""),
                   decision=perm.get("decision", "") or "", result_status="executed" if res.success else "failed",
                   task_id=task_id, origin=origin if origin in ("voice", "hotkey", "window", "agent") else "window",
                   rewind_id=_rewind_id_for_log(),
                   decision_source=getattr(res, "decision_source", None),
                   approval_channel=channel if channel in ("click", "voice", "click_unverified", "unspecified") else None,
                   undo_id=getattr(res, "undo_id", None))
    except Exception:
        pass


def _rewind_id_for_log() -> Optional[str]:
    return CURRENT_REWIND.get()


def _report(counts: Dict[str, int], total: int) -> str:
    restored = counts["restored"]
    parts = [f"Put back {restored} of {total}."]
    if counts["skipped-changed"]:
        parts.append(f"{counts['skipped-changed']} changed since, so I left {'it' if counts['skipped-changed'] == 1 else 'them'}.")
    if counts["skipped-dependent"]:
        parts.append(f"{counts['skipped-dependent']} skipped because they depend on those.")
    if counts["failed"]:
        parts.append(f"{counts['failed']} failed.")
    if counts["wrong-restore"]:
        parts.append(f"{counts['wrong-restore']} didn't come back exactly as before; check them.")
    if counts["irreversible"]:
        parts.append(f"{counts['irreversible']} can't be undone.")
    if len(parts) > 1:
        parts.append("Details are on screen.")
    return " ".join(parts)


# ── parsing "since ..." for the voice intent ─────────────────────────────
def parse_since(text: str, now: Optional[float] = None) -> Optional[float]:
    """'3 pm', '15:30', '3:15 am', '@<unix seconds>', 'an hour ago', '20 minutes ago',
    'this morning' (06:00 today). Today only; a time later than now is refused."""
    import re
    from datetime import datetime, timedelta
    now = time.time() if now is None else now
    t = (text or "").strip().lower()
    m = re.fullmatch(r"@?(\d{9,11}(?:\.\d+)?)", t)            # local_intents.normalize() drops the "@"
    if m:
        value = float(m.group(1))
        return value if value <= now else None
    m = re.fullmatch(r"(an?|\d{1,3}) (minute|minutes|hour|hours) ago", t)
    if m:
        n = 1 if m.group(1) in ("a", "an") else int(m.group(1))
        seconds = n * (3600 if m.group(2).startswith("hour") else 60)
        return now - seconds
    base = datetime.fromtimestamp(now)
    if t == "this morning":
        return base.replace(hour=6, minute=0, second=0, microsecond=0).timestamp()
    m = re.fullmatch(r"(\d{1,2})(?:[: ](\d{2}))?\s*(am|pm|a\.m\.|p\.m\.|a m|p m)?", t)   # "15:30" arrives as "15 30"
    if not m:
        return None
    hour, minute = int(m.group(1)), int(m.group(2) or 0)
    ampm = (m.group(3) or "").replace(".", "").replace(" ", "")
    if ampm == "pm" and hour < 12:
        hour += 12
    if ampm == "am" and hour == 12:
        hour = 0
    if hour > 23 or minute > 59:
        return None
    ts = base.replace(hour=hour, minute=minute, second=0, microsecond=0).timestamp()
    return ts if ts <= now else None
