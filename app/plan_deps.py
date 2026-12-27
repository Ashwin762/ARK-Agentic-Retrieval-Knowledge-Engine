"""
B1 cherry-pick: which steps of a previewed plan need which (docs/proposal_branch.md, section 1).

Everything here works on the plan card's rows (app.preview.build_preview):
the predicted change of every step, already worked out by the preview's
World walk (so "a (2).txt", folders made earlier in the plan, files moved
earlier in the plan are all real predicted paths). Pure functions; nothing
here touches the disk or approves anything.

Step B (later) needs step A (earlier) when:
  * B is "decided after" A (A reads untrusted content; R3.5);
  * one of B's paths is one of A's paths, or lies inside one of A's paths
    (B acts on something A creates, copies, moves or renames; B's destination
    is inside a folder A creates; or B touches a path A touched earlier);
  * A and B act on the same window or the same setting.

Refused steps never run, so they can't be ticked and nothing needs them.
"""

from __future__ import annotations

import os
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

PATH_KEYS = ("source", "path")


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(p))


def _shown(row: Dict[str, Any]) -> Dict[str, Any]:
    change = row.get("change") or {}
    return change.get("tentative") or change


def paths(row: Dict[str, Any]) -> List[str]:
    c = _shown(row)
    return [_norm(c[k]) for k in PATH_KEYS if isinstance(c.get(k), str) and c.get(k)]


def keys(row: Dict[str, Any]) -> List[Tuple[str, Any]]:
    c = _shown(row)
    out = []
    if c.get("window_id") is not None and c.get("kind") in ("window", "focus", "close"):
        out.append(("window", c["window_id"]))
    if c.get("kind") == "setting" and c.get("setting"):
        out.append(("setting", c["setting"]))
    return out


def selectable(rows: Iterable[Dict[str, Any]]) -> List[int]:
    return [r["n"] for r in rows if r.get("decision") != "refused"]


def _inside(p: str, base: str) -> bool:
    return p == base or p.startswith(base.rstrip("\\/") + os.sep)


def requires(rows: List[Dict[str, Any]]) -> Dict[int, List[int]]:
    """Direct prerequisites: {n: [earlier step numbers it needs]}, for every
    tickable step (refused steps get no entry and are nobody's prerequisite)."""
    live = [r for r in rows if r.get("decision") != "refused"]
    info = [(r["n"], paths(r), keys(r), r.get("decided_after")) for r in live]
    out: Dict[int, List[int]] = {}
    for j, (nb, pb, kb, after) in enumerate(info):
        need = []
        for na, pa, ka, _ in info[:j]:
            if after is not None and after == na:
                need.append(na)
            elif any(_inside(x, y) for x in pb for y in pa):
                need.append(na)
            elif set(kb) & set(ka):
                need.append(na)
        out[nb] = sorted(need)
    return out


def closure(selected: Iterable[int], req: Dict[int, List[int]]) -> Set[int]:
    """selected plus everything it needs, transitively."""
    out, todo = set(), list(selected)
    while todo:
        n = todo.pop()
        if n in out:
            continue
        out.add(n)
        todo.extend(req.get(n, ()))
    return out


def dependents(n: int, req: Dict[int, List[int]]) -> Set[int]:
    """Everything that needs n, transitively (not n itself)."""
    out, changed = set(), True
    while changed:
        changed = False
        for m, need in req.items():
            if m not in out and (n in need or out.intersection(need)):
                out.add(m)
                changed = True
    return out


def toggle(selected: Iterable[int], n: int, on: bool, req: Dict[int, List[int]]) -> Tuple[Set[int], List[int]]:
    """Tick or untick step n the way the card does: unticking also unticks
    everything that needs it; ticking also ticks everything it needs.
    Returns (new selection, the other steps that changed)."""
    sel = set(selected)
    if on:
        new = sel | closure([n], req)
    else:
        new = sel - ({n} | dependents(n, req))
    return new, sorted((new ^ sel) - {n})


def _label(row: Optional[Dict[str, Any]]) -> str:
    if not row:
        return "an earlier step"
    return str(row.get("summary") or row.get("tool") or "an earlier step")[:120]


def problems(rows: List[Dict[str, Any]], selected: Iterable[Any]) -> List[str]:
    """Why a selection can't be approved as sent ([] = it can). The server
    always runs this; it never trusts the window to have closed the selection."""
    by_n = {r["n"]: r for r in rows}
    sel = list(selected)
    out = []
    if not sel:
        return ["Tick at least one step, or press Cancel."]
    bad = [x for x in sel if not isinstance(x, int) or isinstance(x, bool)]
    if bad:
        return ["Step numbers must be whole numbers."]
    if len(set(sel)) != len(sel):
        out.append("A step was sent twice.")
    for n in sorted(set(sel)):
        if n not in by_n:
            out.append(f"Step {n} isn't on this card.")
        elif by_n[n].get("decision") == "refused":
            out.append(f"Step {n} is refused, so it can't be ticked.")
    if out:
        return out
    req = requires(rows)
    s = set(sel)
    for n in sorted(s):
        for m in req.get(n, []):
            if m not in s:
                out.append(f"Step {n} needs step {m} ({_label(by_n.get(m))}), which isn't ticked.")
    return out


def untick_message(changed: List[int], n: int, rows: List[Dict[str, Any]]) -> str:
    """"Also unticked: steps 2 and 3 (they need step 1).\""""
    if not changed:
        return ""
    nums = [str(x) for x in changed]
    listed = nums[0] if len(nums) == 1 else ", ".join(nums[:-1]) + " and " + nums[-1]
    word = "step" if len(nums) == 1 else "steps"
    verb = "needs" if len(nums) == 1 else "need"
    return f"Also unticked: {word} {listed} ({'it' if len(nums) == 1 else 'they'} {verb} step {n})."


def tick_message(changed: List[int], n: int) -> str:
    if not changed:
        return ""
    nums = [str(x) for x in changed]
    listed = nums[0] if len(nums) == 1 else ", ".join(nums[:-1]) + " and " + nums[-1]
    return f"Also ticked: step{'s' if len(nums) > 1 else ''} {listed} (step {n} needs {'it' if len(nums) == 1 else 'them'})."
