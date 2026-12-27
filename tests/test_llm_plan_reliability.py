"""
R3.5 manual measurement, NOT part of the default suite: how reliably the
real Groq planner turns "clean up the test folder" into a valid plan that
reaches the plan card. Skipped unless pytest runs with --real-groq
(marker llm_reliability; see tests/conftest.py).

  pytest --real-groq -p no:randomly tests/test_llm_plan_reliability.py -s

10 runs on a fresh 25-file folder, then 10 on a fresh 12-file folder. The
folder path and its file names are given as request context (what the
window would pass for a selected folder); the request text is exactly
"clean up the test folder". Prompts are the production prompts, untouched.
Every LLM call is counted and a hard budget of 30 stops the runs. Each plan
card is cancelled, so nothing is ever executed; the folder is checked to be
unchanged. Results go to ARK_LLM_RELIABILITY_OUT (JSON) if set, and stdout.
"""

import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.llm_reliability

GOAL = "clean up the test folder"
BUDGET = 30
RUNS = 10
STATE = {"calls": 0, "results": []}


class BudgetExceeded(RuntimeError):
    pass


class Counting:
    def __init__(self, inner):
        self._inner = inner

    def invoke(self, *a, **k):
        if STATE["calls"] >= BUDGET:
            raise BudgetExceeded(f"LLM call budget of {BUDGET} reached")
        STATE["calls"] += 1
        return self._inner.invoke(*a, **k)

    def __getattr__(self, name):
        return getattr(self._inner, name)


def make_folder(n: int) -> Path:
    base = Path(tempfile.mkdtemp(prefix=f"ark-llm-{n}-"))
    names = ([f"invoice-{i:02}.pdf" for i in range(8)] + [f"IMG_{i:04}.jpg" for i in range(7)]
             + [f"old-setup-{i}.tmp" for i in range(5)] + ["notes.txt", "report-final.docx", "report-final (1).docx",
                                                          "budget.xlsx", "todo.txt"])[:n]
    for i, name in enumerate(names):
        (base / name).write_bytes(os.urandom(300 + 17 * i))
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
    yield host, mgr, reg
    rewind.configure(None, None)


def one_run(host, mgr, reg, n_files: int, run: int) -> dict:
    base = make_folder(n_files)
    before = digest(base)
    out = {"files": n_files, "run": run, "plan_valid": False, "steps": 0, "card_shown": False, "llm_calls": 0,
           "by_action": {}, "refused": 0, "failures": []}
    calls0 = STATE["calls"]
    try:
        task = host.submit_task(GOAL, context={"test_folder": str(base), "files": sorted(p.name for p in base.iterdir())})
        plan = task.result.plan if task.result else None
        steps = [s for s in (plan.steps if plan else []) if s.tool_name not in ("approve_plan", "approve_plan_click")]
        out["steps"] = len(steps)
        unknown = [s.tool_name for s in steps if not s.tool_name or not reg.has(s.tool_name)]
        if task.status.value == "waiting_for_approval" and task.pending_approval_id:
            req = mgr.get_request(task.pending_approval_id)
            out["card_shown"] = req.tool_name in ("approve_plan", "approve_plan_click")
            if out["card_shown"]:
                rows = req.arguments["steps"]
                out["refused"] = sum(1 for r in rows if r["decision"] == "refused")
                for r in rows:
                    k = (r.get("change") or {}).get("kind", "?")
                    out["by_action"][k] = out["by_action"].get(k, 0) + 1
                out["failures"] += [f"step {r['n']} refused: {r.get('reason')}" for r in rows if r["decision"] == "refused"][:5]
            else:
                out["failures"].append(f"no plan card; first approval was {req.tool_name}")
            mgr.deny(task.pending_approval_id, reason="reliability run: never executed")
        else:
            out["failures"].append(f"status {task.status.value}: {str(task.error)[:300]}")
        out["plan_valid"] = bool(steps) and not unknown and out["refused"] == 0 and out["card_shown"]
        if unknown:
            out["failures"].append(f"unknown tools: {unknown}")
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
@pytest.mark.parametrize("n_files", [25, 12])
def test_real_llm_cleanup_plan_reliability(real_stack, n_files):
    host, mgr, reg = real_stack
    for run in range(1, RUNS + 1):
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
