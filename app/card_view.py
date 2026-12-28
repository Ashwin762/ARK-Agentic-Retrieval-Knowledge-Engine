"""
What an approval card shows, for the cards that carry structure (R3.5):
the plan card (approve_plan / approve_plan_click), the rewind card
(run_rewind), the drift pause (a plan step that changed since the plan was
approved) and the red-line pause (a plan step whose target came from
untrusted content). Built once here and attached by the /approvals
serializer as "card_view", so the Electron approvals panel and the
assistant's overlay show the same thing and neither shows raw JSON.

The view is display-only: it is NOT part of the hashed approval artifact
and approving still goes through the approval manager exactly as before.
Every string that came from the system (file names, window titles) is
neutralized to one inert line before it is shown.
"""

import ntpath
import os
from typing import Any, Dict, List, Optional

PLAN_TOOLS = ("approve_plan", "approve_plan_click")
DRIFT_PREFIX = "Changed since you approved the plan:"
RED_LINE_PREFIX = "Red line:"
MAX_STEPS = 100
MAX_TEXT = 300

BADGES = {"runs": "runs", "asks": "asks", "refused": "refused", "later": "decided later", "restores": "puts back"}


def _clean(text: Any, limit: int = MAX_TEXT) -> str:
    s = " ".join(str(text if text is not None else "").split())
    s = "".join(ch for ch in s if ch.isprintable())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _display_case(path: Optional[str]) -> Optional[str]:
    """A path as it is spelled on disk (Windows paths are case-insensitive, and the
    planner may have lower-cased the user's folder). Display only: the steps'
    arguments, their hashes and the engine's decisions never see this."""
    if not path or not isinstance(path, str):
        return path
    try:
        norm = ntpath.normpath(path)
        drive, rest = ntpath.splitdrive(norm)
        if not drive or not os.path.exists(norm):
            return path
        out = drive.upper() if len(drive) == 2 else drive
        for part in [p for p in rest.split("\\") if p]:
            match = next((e.name for e in os.scandir(out + "\\") if e.name.lower() == part.lower()), None) \
                if os.path.isdir(out + "\\") else None
            out = out + "\\" + (match or part)
        return out
    except (OSError, ValueError):
        return path


def _outcome(steps: List[Dict[str, Any]], setup: Optional[str] = None) -> str:
    """The plan's result in one line, e.g. "Organises 38 files into 5 folders"."""
    live = [s for s in steps if s.get("badge") != "refused"]
    moves = [s for s in live if s.get("action") == "Move"]
    folders = [s for s in live if s.get("action") == "Create folder"]
    apps = [s for s in live if s.get("action") == "Open app"]
    windows = [s for s in live if str(s.get("action") or "").startswith("Window:")]
    levels = [s for s in live if s.get("action") in ("Volume", "Brightness")]
    done = moves + folders + apps + windows + levels
    others = [s for s in live if s not in done and s.get("note") != "reads only"]
    parts = []
    if moves:
        dest = {ntpath.dirname(s.get("after") or "") for s in moves}
        n_dest = len(folders) or len(dest)
        parts.append(f"organises {len(moves)} file{'s' if len(moves) != 1 else ''} into "
                     f"{n_dest} folder{'s' if n_dest != 1 else ''}")
    elif folders:
        parts.append(f"makes {len(folders)} folder{'s' if len(folders) != 1 else ''}")
    if apps:
        parts.append(f"opens {', '.join(_clean(s.get('after'), 40) for s in apps)}")
    if windows:
        parts.append(f"arranges {len(windows)} window{'s' if len(windows) != 1 else ''}")
    for s in levels:
        parts.append(f"sets {str(s.get('action')).lower()} to {_clean(s.get('after'), 10)}")
    if others:
        parts.append(f"changes {len(others)} other thing{'s' if len(others) != 1 else ''}")
    text = ", ".join(parts)
    if setup:
        return f"Sets up {setup}: {text}" if text else f"Sets up {setup}"
    return text[:1].upper() + text[1:]


def _root(paths: List[str]) -> Optional[str]:
    paths = [p for p in paths if isinstance(p, str) and (":\\" in p or p.startswith("\\\\"))]
    if not paths:
        return None
    try:
        root = ntpath.commonpath([ntpath.normpath(p) for p in paths])
    except ValueError:
        return None
    # a file path's own folder is the root when there's only one path
    if len(set(paths)) == 1 and ntpath.splitext(root)[1]:
        root = ntpath.dirname(root)
    return root or None


def _rel(path: Any, root: Optional[str]) -> str:
    if not isinstance(path, str):
        return ""
    p = ntpath.normpath(path)
    if root:
        try:
            r = ntpath.relpath(p, root)
            if not r.startswith(".."):
                # relpath goes through GetFullPathName, which drops a trailing dot or
                # space: show the name the step really asks for
                want = ntpath.basename(path.rstrip("\\/"))
                if r != "." and want != ntpath.basename(r) and want.rstrip(". ") == ntpath.basename(r):
                    r = ntpath.join(ntpath.dirname(r), want)
                return _clean(r.replace("\\", "/") if r != "." else ntpath.basename(root))
        except ValueError:
            pass
    return _clean(p)


def _paths_of(change: Dict[str, Any]) -> List[str]:
    c = change.get("tentative") or change
    return [c[k] for k in ("source", "path") if isinstance(c.get(k), str)]


def _size(n: Any) -> str:
    if not isinstance(n, int):
        return ""
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024.0
    return ""


def _rect(r: Any) -> str:
    if isinstance(r, (list, tuple)) and len(r) == 4:
        x1, y1, x2, y2 = r
        return f"{x2 - x1}×{y2 - y1} at ({x1}, {y1})"
    return _clean(r)


def describe_change(tool: str, change: Dict[str, Any], root: Optional[str]) -> Dict[str, str]:
    """{"action", "before", "after", "note"} for one step's (dry-run) change."""
    out = _describe_change(tool, change, root)
    c = (change or {}).get("tentative") or change or {}
    if c.get("online_only"):            # A2: a cloud placeholder's content was never read
        from app.preview import ONLINE_ONLY_NOTE
        out["note"] = ", ".join(x for x in (out.get("note"), ONLINE_ONLY_NOTE) if x)
    return out


def _describe_change(tool: str, change: Dict[str, Any], root: Optional[str]) -> Dict[str, str]:
    c = change.get("tentative") or change or {}
    k = c.get("kind")
    files = [i for i in c.get("items") or [] if isinstance(i, (list, tuple)) and len(i) == 3]
    total = sum(i[2] or 0 for i in files if i[1] == "file")
    extra = f"{len(files) - 1} items inside" if len(files) > 1 else ""
    if k == "file_create":
        return {"action": "Create file", "before": "", "after": _rel(c["path"], root), "note": _size(c.get("size"))}
    if k == "dir_create":
        return {"action": "Create folder", "before": "", "after": _rel(c["path"], root), "note": ""}
    if k == "copy":
        return {"action": "Copy", "before": _rel(c["source"], root), "after": _rel(c["path"], root),
                "note": ", ".join(x for x in (_size(total), extra) if x)}
    if k == "move":
        same_dir = ntpath.dirname(ntpath.normpath(c["source"])).lower() == ntpath.dirname(ntpath.normpath(c["path"])).lower()
        note = "to another drive; the original goes to the Recycle Bin" if c.get("cross_volume") else ""
        if c.get("source_kept"):
            note = "to another drive; the original stays"
        return {"action": "Rename" if same_dir else "Move", "before": _rel(c["source"], root),
                "after": _rel(c["path"], root), "note": ", ".join(x for x in (_size(total), extra, note) if x)}
    if k == "recycle":
        if c.get("eligible"):
            return {"action": "Recycle", "before": _rel(c["path"], root), "after": "Recycle Bin",
                    "note": ", ".join(x for x in (_size(total), extra) if x)}
        return {"action": "Can't recycle", "before": _rel(c["path"], root), "after": "",
                "note": _clean(c.get("reason"))}
    if k == "restore":
        return {"action": "Restore", "before": "Recycle Bin", "after": _rel(c["path"], root), "note": ""}
    if k == "window":
        b, a = c.get("before") or {}, c.get("after") or {}
        return {"action": f"Window: {_clean(c.get('program'), 80)}",
                "before": f"{_clean(b.get('state'), 20)} {_rect(b.get('rect'))}".strip(),
                "after": f"{_clean(a.get('state'), 20)} {_rect(a.get('rect'))}".strip(), "note": ""}
    if k == "focus":
        return {"action": "Bring to front", "before": "", "after": _clean(c.get("program"), 80), "note": ""}
    if k == "launch":           # demo review, Part 4: setups
        return {"action": "Open app", "before": "", "after": _clean(c.get("label") or c.get("app"), 80),
                "note": "rewind won't close it"}
    if k == "open_link":        # demo voice, Part 2: quick commands
        return {"action": "Open", "before": "", "after": _clean(c.get("what"), 80), "note": "rewind won't close it"}
    if k == "email_draft":
        note = "you said this address aloud: check it" if c.get("spoken_address") else "you press Send"
        return {"action": "Gmail draft", "before": "", "after": f"to {_clean(c.get('to'), 80)}: "
                f"{_clean(c.get('subject'), 60)}", "note": note}
    if k == "media":
        verb = {"play": "Play", "pause": "Pause", "next": "Next track"}.get(c.get("action"), "Music")
        return {"action": verb, "before": "", "after": "Spotify" if c.get("app") == "spotify" else "current player",
                "note": ""}
    if k == "window_planned":
        where = (c.get("position") or c.get("state") or "").replace("_", " ")
        return {"action": f"Window: {_clean(c.get('program'), 80)}", "before": "once it opens",
                "after": _clean(where, 40), "note": ""}
    if k == "close":
        return {"action": "Close window", "before": _clean(c.get("program"), 80), "after": "", "note": "can't be undone"}
    if k == "setting":
        return {"action": _clean(str(c.get("setting", "setting")).replace("_", " ").capitalize(), 40),
                "before": _clean(c.get("before"), 40), "after": _clean(c.get("after"), 40), "note": ""}
    if k == "problem":
        return {"action": tool.replace("_", " ").capitalize(), "before": "", "after": "", "note": _clean(c.get("problem"))}
    if k == "read":
        return {"action": tool.replace("_", " ").capitalize(), "before": "", "after": "", "note": "reads only"}
    return {"action": tool.replace("_", " ").capitalize(), "before": "", "after": "",
            "note": "can't be previewed; it asks on its own"}


def _numbers(ns: List[int]) -> str:
    """[3, 5, 6, 7, 9] -> "steps 3, 5–7 and 9"."""
    ns = sorted(set(ns))
    if not ns:
        return ""
    runs, start, prev = [], ns[0], ns[0]
    for n in ns[1:] + [None]:
        if n is not None and n == prev + 1:
            prev = n
            continue
        runs.append(str(start) if start == prev else f"{start}–{prev}")
        if n is not None:
            start = prev = n
    body = runs[0] if len(runs) == 1 else ", ".join(runs[:-1]) + " and " + runs[-1]
    return ("step " if len(ns) == 1 else "steps ") + body


def _plan_view(args: Dict[str, Any], click_only: bool) -> Dict[str, Any]:
    rows = [r for r in args.get("steps") or [] if isinstance(r, dict)][:MAX_STEPS]
    paths = [p for r in rows for p in _paths_of(r.get("change") or {})]
    root = _root(paths)
    from app import plan_deps
    needs = plan_deps.requires(rows)
    steps, red, cannot = [], [], []
    for r in rows:
        change = r.get("change") or {}
        d = describe_change(str(r.get("tool") or ""), change, root)
        decision = r.get("decision") if r.get("decision") in BADGES else "asks"
        later = r.get("decided_after")
        note = d["note"]
        if decision == "later" and later:
            note = (note + "; " if note else "") + f"decided after step {later}"
        elif decision == "refused" and r.get("reason"):
            note = (note + "; " if note else "") + _clean(r.get("reason"), 160)
        step = {"n": r.get("n"), "action": d["action"], "before": d["before"], "after": d["after"], "note": note,
                "badge": decision, "badge_text": BADGES[decision], "red_line": bool(r.get("untrusted_target")),
                # B1 cherry-pick: tickable, what it needs (direct), which intent rule it came from
                "selectable": decision != "refused", "requires": needs.get(r.get("n"), []),
                "rule": r.get("rule") if isinstance(r.get("rule"), int) else None}
        steps.append(step)
        if step["red_line"]:
            red.append(f"Step {r.get('n')}: {d['action'].lower()} {d['before'] or d['after']} — the target came from "
                       "untrusted content (a web page, document or other app). It needs its own click.")
        kind = (change.get("tentative") or change).get("kind")
        if kind in ("close", "unpreviewable", "launch", "open_link", "email_draft"):
            cannot.append(f"Step {r.get('n')}: {d['action']} {d['before'] or d['after']}".strip())
    n_change = sum(1 for s in steps if s["badge"] != "refused" and s["note"] != "reads only")
    counts = [{"label": str(k), "n": int(v)} for k, v in (args.get("counts") or {}).items()
              if k not in ("read", "decided_later") and isinstance(v, int)]
    affected = args.get("affected") or {}
    groups = []
    for key, label in (("folders", "Folders"), ("apps", "Apps"), ("settings", "Settings")):
        items = [x for x in affected.get(key) or [] if isinstance(x, str)]
        if items:
            groups.append({"label": label, "items": [_rel(x, root) if key == "folders" else
                                                     _clean(x.replace("_", " "), 80) for x in items][:20]})
    decided_later = sorted({s.get("decided_after") for s in rows if s.get("decided_after")})
    rule_lines = [x for x in (args.get("rules") or [])[:20] if isinstance(x, str)]
    rule_groups = []
    for k, line in enumerate(rule_lines, 1):
        members = [s["n"] for s in steps if s["rule"] == k and s["selectable"]]
        if members:
            rule_groups.append({"k": k, "text": _clean(line, 200), "steps": members})
    # B2: blast radius -- findings, what wasn't checked (never shown as clean), and what came back clean
    from app import blast_radius
    blast = blast_radius.view(args.get("blast"))
    if blast:
        blast = {k: ([_clean(x, 260) for x in v][:60] if isinstance(v, list) else _clean(v, 400) if v else "")
                 for k, v in blast.items()}
        irr = ((args.get("blast") or {}).get("signals") or {}).get("irreversible") or {}
        if irr.get("status") != "not_checked":
            cannot = []          # the blast radius lists what can't be undone, with the reason
    skipped = [n for n in args.get("skipped") or [] if isinstance(n, int)]
    total = int(args.get("of") or len(rows))
    risk, needs_click = _plan_risk(args, click_only)
    # B3: the rehearsal's Result panel (folded tree, status, mismatch banner)
    from app import rehearsal
    result = rehearsal.view(args.get("rehearsal"))
    if result:
        result = _clean_result(result)
    narrowed = bool(args.get("selected"))
    selectable = sum(1 for s in steps if s["selectable"]) > 1
    return {
        "kind": "plan",
        "title": f"ARK wants to make {n_change} change{'s' if n_change != 1 else ''}",
        "subtitle": f"in {_clean(_display_case(root))}" if root else "",
        # demo review: the result first, in one line (display only)
        "outcome": _outcome(steps, _clean(args.get("setup"), 40) if args.get("setup") else None),
        # demo automation: why this card appeared ("Your automation 'Sort PDFs' found 3 new files.")
        "why": _clean((args.get("automation") or {}).get("reason"), 200) if isinstance(args.get("automation"), dict) else "",
        "counts": counts,
        "affected": groups,
        "steps": steps,
        "red_lines": red,
        "cannot_undo": cannot,
        "blast": blast,
        "changes": [_clean(x, 240) for x in (args.get("changed_by_selection") or [])[:20] if isinstance(x, str)],
        "changes_title": "Changed because of the steps you unticked" if args.get("changed_by_selection") else "",
        "left_alone": [],
        # B1: checkboxes (the card is tickable when more than one step can run)
        "selectable": selectable,
        "digest": str(args.get("digest") or ""),
        "total": total,
        "rule_groups": rule_groups if selectable else [],
        "notes": ([f"You ticked {len(steps)} of {total} steps. Unticked, so they won't run: "
                   f"{_numbers(skipped)}."] if narrowed and skipped else [])
                 + (([] if (selectable and rule_groups)          # the rules are the checkboxes above
                     else ["Planned from these rules (ARK applied them to each file itself):"]
                     + [_clean(x, 200) for x in rule_lines])
                  + ([f"{int(args.get('untouched') or 0)} file(s) no rule matched are left alone."]
                     if args.get("untouched") else [])
                  if args.get("rules") else [])
                 + ([f"Steps after step {decided_later[0]} are decided once it has run (it reads untrusted content); "
                   "any of them whose target comes from that content will ask for its own click."] if decided_later else [])
                 + (["Some steps are refused and won't run."] if any(s["badge"] == "refused" for s in steps) else [])
                 + ([f"Left out of this setup (turned off on this computer): "
                     f"{'; '.join(_clean(x, 80) for x in args.get('setup_skipped')[:6])}."]
                    if args.get("setup") and isinstance(args.get("setup_skipped"), list) and args.get("setup_skipped")
                    else [])
                 + (["Rewind puts back the window places and levels; it won't close the apps this opens."]
                    if args.get("setup") and any(s["action"] == "Open app" for s in steps) else [])
                 + (["This conversation included untrusted content, so nothing in this plan runs without your click."]
                    if args.get("tainted") else [])
                 + ([_clean(x, 200) for x in ((args.get("automation") or {}).get("notes") or [])[:4] if isinstance(x, str)]
                    + ["An automation prepared this card. Nothing runs until you click."]
                    if isinstance(args.get("automation"), dict) else []),
        "result": result,
        "step_by_step": bool(result and result.get("step_by_step")),
        "approve_label": ("Approve step by step" if result and result.get("step_by_step")
                          else f"Approve all {n_change}" if n_change > 1 else "Approve"),
        "cancel_label": "Cancel",
        "click_only": click_only,
        # B2 fixes: the badge shows the highest real step risk, not the CRITICAL rating of the
        # approve_plan_click tool (display only: the approval and the engine are unchanged)
        "risk": risk,
        "needs_click": needs_click,
        # B4: "Show me another way" (every folder-organising card), the ambiguity offer
        # (only when the intent validator flagged it), and the note after a branch request
        "another_way": bool(args.get("rules")) and not narrowed and not args.get("branch"),
        "another_way_offer": ("There's another reasonable way: show it"
                              if args.get("another_way") and not narrowed and not args.get("branch") else ""),
        "branch_note": _clean(args.get("branch_note"), 120) if args.get("branch_note") else "",
    }


BRANCH_LABELS = ("A", "B")


def _tree_view(tree: Any) -> List[Dict[str, Any]]:
    """The branch's resulting folder, folded to folders with counts (the
    window expands a folder to its file names)."""
    out = []
    for node in (tree if isinstance(tree, list) else [])[:60]:
        if not isinstance(node, dict):
            continue
        folder = str(node.get("folder") or "")
        out.append({"folder": _clean(folder, 120) if folder else "(this folder)",
                    "count": int(node.get("count") or 0),
                    "files": [_clean(x, 120) for x in (node.get("files") or [])[:50] if isinstance(x, str)]})
    return out


def _branches_view(args: Dict[str, Any]) -> Dict[str, Any]:
    """B4: two ways side by side. Each column is that branch's own plan card
    view (rule lines, counts, blast radius, rehearsal) plus the resulting
    tree; the differences are in plain words. Always a click."""
    columns, why = [], []
    for entry in (args.get("branches") or [])[:2]:
        if not isinstance(entry, dict) or entry.get("label") not in BRANCH_LABELS:
            continue
        card = entry.get("card") if isinstance(entry.get("card"), dict) else {}
        view = _plan_view(card, bool(entry.get("click_only")))
        view.update({"label": entry["label"], "summary": _clean(entry.get("summary"), 160),
                     "tree": _tree_view(entry.get("tree")), "another_way": False, "another_way_offer": "",
                     "choose_label": f"Choose {entry['label']}"})
        columns.append(view)
        if view.get("needs_click"):
            why.append(f"branch {entry['label']}: " + view["needs_click"][len("Needs a click: "):].rstrip("."))
    folder = args.get("folder")
    where = os.path.basename(str(folder).rstrip("\\/")) if folder else ""
    return {
        "kind": "branches",
        "title": "Two ways to organise " + (_clean(where, 80) if where else "this folder"),
        "subtitle": f"in {_clean(_display_case(folder))}" if folder else "",
        "columns": columns,
        "differences": [_clean(x, 200) for x in (args.get("differences") or [])[:10] if isinstance(x, str)],
        "digest": str(args.get("digest") or ""),
        "counts": [], "affected": [], "steps": [], "red_lines": [], "cannot_undo": [], "changes": [],
        "left_alone": [],
        "notes": ["Pick one way with its Choose button; the other way is discarded and never runs."],
        "approve_label": "", "cancel_label": "Cancel",
        "click_only": True,
        "risk": max((c.get("risk") or "medium" for c in columns), key=lambda r: RISKS.index(r) if r in RISKS else 1,
                    default="medium"),
        "needs_click": "Needs a click: picking a way is always a click" + ("; " + "; ".join(why) if why else "") + ".",
    }


def _clean_result(result: Dict[str, Any]) -> Dict[str, Any]:
    """Every string in the Result panel neutralized to one inert line."""
    out = {}
    for k, v in result.items():
        if k == "nodes":
            out[k] = [{kk: (_clean(vv, 200) if isinstance(vv, str) else vv) for kk, vv in n.items()}
                      for n in v[:MAX_TREE_NODES]]
        elif isinstance(v, list):
            out[k] = [_clean(x, 300) for x in v][:100]
        elif isinstance(v, str):
            out[k] = _clean(v, 400)
        else:
            out[k] = v
    return out


MAX_TREE_NODES = 400
RISKS = ("low", "medium", "high", "critical")
FOUND_PHRASES = {"irreversible": "", "shortcuts": "shortcuts", "open_files": "open files",
                 "git": "git-tracked files", "sensitive": "sensitive folders"}
UNCHECKED_PHRASES = {"irreversible": "undo", "shortcuts": "shortcuts", "open_files": "open files", "git": "git",
                     "sensitive": "sensitive folders"}


def _plan_risk(args: Dict[str, Any], click_only: bool):
    """(highest real step risk, "Needs a click: <reason>" or "")."""
    risk = str(args.get("max_risk") or "").lower()
    if risk not in RISKS:
        risk = "medium"
    if not click_only:
        return risk, ""
    why = []
    if risk in ("high", "critical"):
        why.append(f"a step is {risk.upper()} risk")
    blast = args.get("blast") if isinstance(args.get("blast"), dict) else {}
    kinds = [k for k in blast.get("finding_kinds") or [] if k in FOUND_PHRASES]
    if "irreversible" in kinds:
        why.append("a step can't be undone")
    found = [FOUND_PHRASES[k] for k in kinds if k != "irreversible"]
    if found:
        why.append("it also touches " + " and ".join(found))
    unchecked = [UNCHECKED_PHRASES.get(k, str(k)) for k in blast.get("unchecked_kinds") or []]
    if unchecked:
        why.append(_clean(", ".join(unchecked), 120) + " couldn't be fully checked")
    reh = args.get("rehearsal") if isinstance(args.get("rehearsal"), dict) else {}
    if reh.get("mismatch"):
        why.append("the rehearsal disagreed with the preview")
    elif reh.get("click_only"):
        why.append("not every step could be rehearsed")
    return risk, "Needs a click: " + ("; ".join(why) if why else "this card asks for a click") + "."


def _rewind_view(args: Dict[str, Any]) -> Dict[str, Any]:
    restore = [_clean(x) for x in args.get("restore") or []][:MAX_STEPS]
    n = len(restore)
    return {
        "kind": "rewind",
        "title": f"ARK wants to put back {n} change{'s' if n != 1 else ''}" if n else "There's nothing ARK can put back",
        "subtitle": "Each one is checked again just before it's put back.",
        "counts": [{"label": "put back", "n": n}] + ([{"label": "left alone", "n": len(args.get("skip") or [])}]
                                                    if args.get("skip") else []),
        "affected": [],
        "steps": [{"n": i + 1, "action": t, "before": "", "after": "", "note": "", "badge": "restores",
                   "badge_text": BADGES["restores"], "red_line": False} for i, t in enumerate(restore)],
        "red_lines": [],
        "cannot_undo": [_clean(str(x).replace("_", " ")).capitalize() for x in args.get("cannot_undo") or []][:50],
        "changes": [],
        "left_alone": [_clean(x) for x in args.get("skip") or []][:50],
        "notes": [],
        "approve_label": f"Put back {n}" if n > 1 else "Put it back",
        "cancel_label": "Cancel",
        "click_only": True,
        **_rewind_risk(args),
    }


def _rewind_risk(args: Dict[str, Any]) -> Dict[str, str]:
    """A4 (as B2 fix A2 for plan cards): the highest real risk of the steps it
    puts back, plus why it needs a click, instead of the CRITICAL rating of
    run_rewind. Display only; the approval and its hash are unchanged."""
    from app import rewind
    try:
        risk = rewind.inverse_max_risk(args.get("plan_id"))
    except Exception:
        risk = None
    why = ["a rewind is always confirmed with a click"]
    if risk in ("high", "critical"):
        why.append(f"a step it puts back is {risk.upper()} risk")
    out = {"needs_click": "Needs a click: " + "; ".join(why) + "."}
    if risk:
        out["risk"] = risk
    return out


def _research_view(args: Dict[str, Any]) -> Dict[str, Any]:
    """Research with ARK: the one approval for the whole task. Names no private item."""
    n = int(args.get("private_count") or 0)
    web = bool(args.get("web"))
    if args.get("scope") == "demo":
        title = "Search the demo folder (C:\\ARK-shots\\demo\\Research)"
    else:
        title = f"Search this laptop, except {n} private item{'s' if n != 1 else ''}" if n else \
            "Search this laptop (no private items marked yet)"
    steps = [
        "Search the index of your documents for the question's words",
        "Open and re-read the best files; File Explorer shows the best one and up to 3 sources open on screen",
    ]
    if web:
        steps.append("Search the web and open up to 3 pages (official, university and research sites first)")
    steps.append("Send the best short passages (never whole files) to the model to write a cited briefing")
    return {
        "kind": "research",
        "title": title,
        "subtitle": _clean(args.get("question")),
        "counts": [],
        "affected": [],
        "steps": [{"n": i + 1, "action": t, "before": "", "after": "", "note": "", "badge": "runs",
                   "badge_text": BADGES["runs"], "red_line": False} for i, t in enumerate(steps)],
        "red_lines": [],
        "cannot_undo": [],
        "changes": [],
        "left_alone": [],
        "notes": [
            "Read-only: nothing on your laptop is changed, moved or deleted. Only the best short passages "
            "go to the model.",
            "Web: allowed for this task. The question's key words go to a web search, and up to 3 public "
            "pages are opened." if web else "Web: not used.",
            "Never opened: your private items, Windows, Program Files, AppData, hidden and system folders, "
            "credential and key files, browser data and online-only cloud files.",
            "Text inside files and web pages is treated as data; it can't start anything or widen this search.",
        ],
        "approve_label": "Start research",
        "cancel_label": "Cancel",
        "click_only": True,
        "risk": "high",
        "needs_click": ("Needs a click: research reads your files (this time only the demo folder)."
                        if args.get("scope") == "demo" else
                        "Needs a click: research reads files anywhere on this laptop."),
    }


def _step_view(approval: Dict[str, Any], kind: str) -> Dict[str, Any]:
    from app import preview
    tool = str(approval.get("tool_name") or "")
    args = approval.get("arguments") or {}
    change = preview.dry_run(tool, args) if tool in preview.DRY_RUNS else {"kind": "unpreviewable"}
    root = _root(_paths_of(change))
    d = describe_change(tool, change, root)
    reason = str(approval.get("reason") or "")
    step = {"n": None, "action": d["action"], "before": d["before"], "after": d["after"], "note": d["note"],
            "badge": "asks", "badge_text": BADGES["asks"], "red_line": kind == "red_line"}
    if kind == "drift":
        diffs = [_clean(x) for x in reason[len(DRIFT_PREFIX):].split(";") if x.strip()]
        title, notes, red = "This step changed since you approved the plan", [
            "It won't run unless you approve it again as it is now."], []
    else:
        title = "This step needs its own click"
        text = _clean(reason[len(RED_LINE_PREFIX):].strip())
        red = [text[:1].upper() + text[1:]]
        diffs, notes = [], []
    return {"kind": kind, "title": title, "subtitle": f"in {_clean(root)}" if root else "", "counts": [],
            "affected": [], "steps": [step], "red_lines": red, "cannot_undo": [], "changes": diffs,
            "left_alone": [], "notes": notes, "approve_label": "Approve", "cancel_label": "Cancel",
            "click_only": bool(approval.get("required_channel") == "click")}


def build(approval: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The card view for a serialized approval, or None for a plain one."""
    try:
        tool = approval.get("tool_name")
        args = approval.get("arguments") or {}
        if tool in PLAN_TOOLS:
            return _plan_view(args, approval.get("required_channel") == "click")
        if tool == "run_rewind":
            return _rewind_view(args)
        if tool == "choose_branch":
            return _branches_view(args)
        if tool == "research":
            return _research_view(args)
        reason = str(approval.get("reason") or "")
        if reason.startswith(DRIFT_PREFIX):
            return _step_view(approval, "drift")
        if reason.startswith(RED_LINE_PREFIX):
            return _step_view(approval, "red_line")
    except Exception:
        return None   # never break the approvals list; the plain card still shows
    return None


def spoken(view: Dict[str, Any]) -> str:
    """One short sentence for read-aloud (never an approval)."""
    if view.get("kind") == "branches":
        return (f"{view.get('title', '')}. " + " ".join(view.get("differences") or [])[:300]
                + " Pick one with a click on screen.").replace("  ", " ")
    parts = [view.get("title", "")]
    if view.get("red_lines"):
        parts.append(f"{len(view['red_lines'])} step needs its own click" if len(view["red_lines"]) == 1
                     else f"{len(view['red_lines'])} steps need their own click")
    if view.get("cannot_undo"):
        parts.append(f"{len(view['cannot_undo'])} can't be undone")
    blast = view.get("blast") or {}
    if blast.get("lines"):
        parts.append("it also touches shortcuts, open files, git or sensitive folders; details are on screen")
    if (view.get("result") or {}).get("banner"):
        parts.append("the rehearsal disagreed with the preview, so it can only be approved one step at a time")
    return ". ".join(p for p in parts if p) + ". Confirm on screen."
