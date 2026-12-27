"""
R3.6 manual measurement, NOT part of the default suite: how reliably the real
Groq planner produces a valid bulk-file INTENT (app/bulk_intent.py) for
"clean up the test folder", and whether the expanded plan reaches the plan
card. Skipped unless pytest runs with --real-groq (marker llm_reliability).

  pytest --real-groq -p no:randomly tests/test_llm_intent_reliability.py -s

10 runs on a fresh 25-file folder (the same files as the R3.5 step-planning
runs) and 5 on a fresh 60-file folder that also holds 5 exact duplicates. The
request and context are the same as in R3.5. Prompts are the production
prompts, untouched. Every LLM call is counted; a hard budget of 30 stops the
runs. Each plan card is cancelled, so nothing is executed, and each folder is
checked to be unchanged. ARK_PREVIEW_MAX_STEPS is raised to 100 (the hard
maximum) so a 60-file plan isn't cut by the default 50-step card limit.
Results go to ARK_LLM_RELIABILITY_OUT (JSON) if set, and stdout.
"""

import hashlib
import json
import os
import shutil
import tempfile
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.llm_reliability

GOAL = "clean up the test folder"
# R3.6 default: 10 runs at 25 files + 5 at 60, cap 30. B1 part A reran 5 at 25 only, cap 10:
#   ARK_LLM_RELIABILITY_PLAN=25:5 ARK_LLM_RELIABILITY_BUDGET=10
BUDGET = max(1, min(30, int(os.getenv("ARK_LLM_RELIABILITY_BUDGET", "30"))))
RUNS = {int(k): int(v) for k, v in (part.split(":") for part in
                                    os.getenv("ARK_LLM_RELIABILITY_PLAN", "25:10,60:5").split(","))}
STATE = {"calls": 0, "results": [], "last_raw": None}
RUNTIME = []


class BudgetExceeded(RuntimeError):
    pass


class Counting:
    def __init__(self, inner):
        self._inner = inner

    def invoke(self, *a, **k):
        if STATE["calls"] >= BUDGET:
            raise BudgetExceeded(f"LLM call budget of {BUDGET} reached")
        STATE["calls"] += 1
        r = self._inner.invoke(*a, **k)
        STATE["last_raw"] = getattr(r, "content", str(r))
        STATE.setdefault("raws", []).append(STATE["last_raw"])
        return r

    def __getattr__(self, name):
        return getattr(self._inner, name)


def make_folder(n: int) -> Path:
    base = Path(tempfile.mkdtemp(prefix=f"ark-intent-{n}-"))
    if n == 25:      # exactly the R3.5 folder
        names = ([f"invoice-{i:02}.pdf" for i in range(8)] + [f"IMG_{i:04}.jpg" for i in range(7)]
                 + [f"old-setup-{i}.tmp" for i in range(5)] + ["notes.txt", "report-final.docx",
                                                              "report-final (1).docx", "budget.xlsx", "todo.txt"])
        for i, name in enumerate(names):
            (base / name).write_bytes(os.urandom(300 + 17 * i))
        return base
    names = ([f"invoice-{i:02}.pdf" for i in range(12)] + [f"IMG_{i:04}.jpg" for i in range(12)]
             + [f"screenshot-{i}.png" for i in range(6)] + [f"setup-{i}.tmp" for i in range(8)]
             + [f"letter-{i}.docx" for i in range(6)] + [f"sheet-{i}.xlsx" for i in range(4)]
             + ["notes.txt", "todo.txt", "ideas.txt", "readme.txt"] + [f"backup-{i}.zip" for i in range(3)])
    for i, name in enumerate(names):
        p = base / name
        p.write_bytes(os.urandom(300 + 17 * i))
        if name.endswith(".tmp") and i % 2 == 0:
            old = time.time() - 60 * 86400
            os.utime(p, (old, old))
    copies = {"invoice-03 (1).pdf": "invoice-03.pdf", "invoice-07 - Copy.pdf": "invoice-07.pdf",
              "IMG_0004 (1).jpg": "IMG_0004.jpg", "IMG_0009 - Copy.jpg": "IMG_0009.jpg",
              "letter-2 (2).docx": "letter-2.docx"}
    for copy, original in copies.items():
        shutil.copyfile(base / original, base / copy)        # 5 exact duplicates -> 60 files
    assert len(list(base.iterdir())) == 60
    return base


def digest(base: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(base.rglob("*")):
        h.update(str(p.relative_to(base)).encode())
        if p.is_file():
            h.update(p.read_bytes())
    return h.hexdigest()


@pytest.fixture
def real_stack(monkeypatch):
    from app import rewind, user_policy
    from app.agent_runtime import AgentLimits, AgentRuntime
    from app.approval_manager import ApprovalManager
    from app.execution_boundary import ExecutionBoundary
    from app.local_agent import HostConfig, LocalAgentHost
    from app.permission_engine import PermissionEngine, PermissionPolicy
    from app.tool_registry import (ToolRegistry, build_file_tools, build_plan_approval_tools,
                                   build_undo_action_tool, build_rewind_tools)
    monkeypatch.setenv("ARK_PREVIEW_MAX_STEPS", "100")
    original = AgentRuntime._get_llm
    monkeypatch.setattr(AgentRuntime, "_get_llm", lambda self, *a, **k: Counting(original(self, *a, **k)))
    reg = ToolRegistry()
    for t in build_file_tools() + build_plan_approval_tools() + [build_undo_action_tool()] + build_rewind_tools():
        reg.register(t)
    mgr = ApprovalManager()
    boundary = ExecutionBoundary(reg, PermissionEngine(PermissionPolicy.default(), approval_manager=mgr,
                                                       user_policy=user_policy.decide_for_engine), approval_manager=mgr)
    rewind.configure(boundary, mgr)
    runtime = AgentRuntime(boundary, reg, approval_manager=mgr, limits=AgentLimits(max_replans=0))
    host = LocalAgentHost(runtime, config=HostConfig(), approval_manager=mgr)
    host.start()
    RUNTIME[:] = [runtime]
    yield host, mgr, reg
    rewind.configure(None, None)


def one_run(host, mgr, reg, n_files: int, run: int) -> dict:
    from app import bulk_intent
    base = make_folder(n_files)
    before = digest(base)
    out = {"files": n_files, "run": run, "intent_valid": False, "rules": 0, "expanded_steps": 0, "card_shown": False,
           "card_steps": 0, "by_tool": {}, "refused": 0, "llm_calls": 0, "failures": [], "rule_lines": []}
    calls0 = STATE["calls"]
    STATE["last_raw"] = None
    STATE["raws"] = []
    try:
        task = host.submit_task(GOAL, context={"test_folder": str(base), "files": sorted(p.name for p in base.iterdir())})
        raw = STATE["last_raw"]
        out["replies"] = []                    # each model reply in this run (B1: a bad first reply is retried once)
        for r in STATE["raws"]:
            if not str(r or "").strip():
                out["replies"].append("empty")
                continue
            try:
                bulk_intent.validate_intent(RUNTIME[0]._extract_json(r))
                out["replies"].append("valid")
            except bulk_intent.IntentError as e:
                out["replies"].append(f"invalid: {str(e)[:120]}")
        if raw is not None:
            parsed = RUNTIME[0]._extract_json(raw)
            try:
                intent = bulk_intent.validate_intent(parsed)
                out["intent_valid"] = True
                out["rules"] = len(intent["rules"])
                expansion = bulk_intent.expand(intent, bulk_intent.read_listing(str(base)))
                out["expanded_steps"] = len(expansion.steps)
                out["rule_lines"] = bulk_intent.rule_lines(intent, expansion)
                out["untouched"] = len(expansion.untouched)
            except bulk_intent.IntentError as e:
                out["failures"].append(f"intent: {e}")
                out["raw_head"] = str(raw)[:300]
        if task.status.value == "waiting_for_approval" and task.pending_approval_id:
            req = mgr.get_request(task.pending_approval_id)
            out["card_shown"] = req.tool_name in ("approve_plan", "approve_plan_click")
            if out["card_shown"]:
                rows = req.arguments["steps"]
                out["card_steps"] = len(rows)
                out["refused"] = sum(1 for r in rows if r["decision"] == "refused")
                for r in rows:
                    out["by_tool"][r["tool"]] = out["by_tool"].get(r["tool"], 0) + 1
                out["failures"] += [f"step {r['n']} refused: {r.get('reason')}" for r in rows
                                    if r["decision"] == "refused"][:5]
            else:
                out["failures"].append(f"no plan card; first approval was {req.tool_name}")
            mgr.deny(task.pending_approval_id, reason="reliability run: never executed")
        else:
            out["failures"].append(f"status {task.status.value}: {str(task.error)[:300]}")
    except BudgetExceeded as e:
        out["failures"].append(str(e))
    except Exception as e:  # recorded, not tuned around
        out["failures"].append(f"{type(e).__name__}: {str(e)[:300]}")
    finally:
        out["llm_calls"] = STATE["calls"] - calls0
        out["folder_unchanged"] = digest(base) == before
        shutil.rmtree(base, ignore_errors=True)
    return out


@pytest.mark.timeout(1800)
@pytest.mark.parametrize("n_files", [25, 60])
def test_real_llm_cleanup_intent_reliability(real_stack, n_files):
    if n_files not in RUNS:
        pytest.skip(f"no {n_files}-file runs in this plan")
    host, mgr, reg = real_stack
    for run in range(1, RUNS[n_files] + 1):
        if STATE["calls"] >= BUDGET:
            STATE["results"].append({"files": n_files, "run": run, "skipped": "LLM call budget reached"})
            continue
        r = one_run(host, mgr, reg, n_files, run)
        STATE["results"].append(r)
        print(json.dumps(r))
        assert r["folder_unchanged"], r
    path = os.getenv("ARK_LLM_RELIABILITY_OUT")
    if path:
        Path(path).write_text(json.dumps({"llm_calls": STATE["calls"], "results": STATE["results"]}, indent=1),
                              encoding="utf-8")
    assert STATE["calls"] <= BUDGET
