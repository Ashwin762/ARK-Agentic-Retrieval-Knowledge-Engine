"""
B4 manual measurement, NOT part of the default suite: how reliably the real
Groq organiser answers the B4 branch prompt (app/bulk_intent.py
BRANCH_SYSTEM_PROMPT) with two valid, different intents for one folder, and
whether both expand. Skipped unless pytest runs with --real-groq (marker
llm_reliability).

  pytest --real-groq -p no:randomly tests/test_llm_branch_reliability.py -s

5 runs on a fresh 25-file folder and 5 on a fresh 60-file folder (the same
folders as the R3.6 intent runs). The request is the user's own words asking
for options, so it goes straight to the branch request: ONE organiser call
per run. The prompt is the production prompt, untouched, and is not tuned
between runs. Every model call is counted; a hard budget of 10 stops the runs
(it can't be raised). Each card is cancelled, so nothing is executed, and
each folder is checked to be unchanged. Results go to ARK_LLM_RELIABILITY_OUT
(JSON, no keys) if set, and stdout.
"""

import json
import os
import shutil
from pathlib import Path

import pytest

from tests.test_llm_intent_reliability import (STATE, BudgetExceeded, RUNTIME, digest, make_folder,  # noqa: F401
                                               real_stack)

pytestmark = pytest.mark.llm_reliability

GOAL = "clean up the test folder and show me two options"
BUDGET = 10                                    # hard cap per measurement (B4; demo Part 1)
# B4: 25:5,60:5. Demo Part 1 (strong tier + one retry): ARK_LLM_BRANCH_PLAN=25:5
RUNS = {int(k): int(v) for k, v in (part.split(":") for part in
                                    os.getenv("ARK_LLM_BRANCH_PLAN", "25:5,60:5").split(","))}
RESULTS = []
TIERS = []


def one_run(host, mgr, n_files: int, run: int) -> dict:
    from app import bulk_intent
    from app.agent_runtime import BRANCH_TOOL
    base = make_folder(n_files)
    before = digest(base)
    out = {"files": n_files, "run": run, "valid": 0, "verdict": "none", "intents_differ": None,
           "expanded": [], "steps": [], "differences": 0, "card": None, "llm_calls": 0, "failures": []}
    calls0 = STATE["calls"]
    STATE["raws"] = []
    try:
        if STATE["calls"] >= BUDGET:
            raise BudgetExceeded(f"LLM call budget of {BUDGET} reached")
        task = host.submit_task(GOAL, context={"test_folder": str(base),
                                               "files": sorted(p.name for p in base.iterdir())})
        raws = list(STATE["raws"])
        out["replies"] = ["empty" if not str(r or "").strip() else "reply" for r in raws]
        out["retried"] = len(raws) > 1
        if raws:
            raw = raws[-1]
            try:
                parsed = RUNTIME[0]._extract_json(raw) if str(raw or "").strip() else None
            except Exception:
                parsed = None
            intents, problems = bulk_intent.validate_branches(parsed)
            out["valid"] = len(intents)
            out["verdict"] = {2: "both valid", 1: "one valid", 0: "none"}[len(intents)]
            out["failures"] += problems[:4]
            listing = bulk_intent.read_listing(str(base))
            exps = []
            for it in intents:
                try:
                    exp = bulk_intent.expand(it, listing)
                    out["expanded"].append(bool(exp.steps))
                    out["steps"].append(len(exp.steps))
                    exps.append(exp)
                except bulk_intent.IntentError as e:
                    out["expanded"].append(False)
                    out["failures"].append(f"expand: {e}")
            if len(intents) == 2:
                out["intents_differ"] = intents[0]["rules"] != intents[1]["rules"]
                if len(exps) == 2:
                    same = [(s["tool_name"], s["arguments"]) for s in exps[0].steps] == \
                           [(s["tool_name"], s["arguments"]) for s in exps[1].steps]
                    out["actions_differ"] = not same
                    out["differences"] = len(bulk_intent.differences(bulk_intent.outcomes(exps[0], listing),
                                                                     bulk_intent.outcomes(exps[1], listing)))
            out["summaries"] = [str(it.get("summary") or "")[:80] for it in intents]
            if not intents:
                out["raw_head"] = str(raw)[:200]
        if task.status.value == "waiting_for_approval" and task.pending_approval_id:
            req = mgr.get_request(task.pending_approval_id)
            out["card"] = "branches" if req.tool_name == BRANCH_TOOL else req.tool_name
            if req.tool_name != BRANCH_TOOL:
                out["card_note"] = req.arguments.get("branch_note")
            mgr.deny(task.pending_approval_id, reason="reliability run: never executed")
        else:
            out["card"] = None
            out["failures"].append(f"status {task.status.value}: {str(task.error)[:200]}")
    except BudgetExceeded as e:
        out["failures"].append(str(e))
    except Exception as e:  # recorded, not tuned around
        out["failures"].append(f"{type(e).__name__}: {str(e)[:200]}")
    finally:
        out["llm_calls"] = STATE["calls"] - calls0
        out["folder_unchanged"] = digest(base) == before
        shutil.rmtree(base, ignore_errors=True)
    return out


@pytest.mark.timeout(1800)
def test_real_llm_branch_reliability(real_stack, monkeypatch):
    import tests.test_llm_intent_reliability as r36
    monkeypatch.setattr(r36, "BUDGET", BUDGET)          # the counting wrapper stops at 10
    host, mgr, reg = real_stack
    from app.agent_runtime import AgentRuntime
    from app.model_gateway import classify_task
    wrapped = AgentRuntime._get_llm

    def recording(self, task_type="planning", text_length=500):      # which tier each request asked for
        TIERS.append(classify_task(task_type, text_length)[0])
        return wrapped(self, task_type, text_length)
    monkeypatch.setattr(AgentRuntime, "_get_llm", recording)
    for n_files, runs in RUNS.items():
        for run in range(1, runs + 1):
            if STATE["calls"] >= BUDGET:
                RESULTS.append({"files": n_files, "run": run, "skipped": "LLM call budget reached"})
                continue
            r = one_run(host, mgr, n_files, run)
            RESULTS.append(r)
            print(json.dumps(r))
            assert r["folder_unchanged"], r
    summary = {"llm_calls": STATE["calls"], "budget": BUDGET, "goal": GOAL, "plan": RUNS, "tiers": sorted(set(TIERS)),
               "both_valid": sum(1 for r in RESULTS if r.get("valid") == 2),
               "one_valid": sum(1 for r in RESULTS if r.get("valid") == 1),
               "none_valid": sum(1 for r in RESULTS if "valid" in r and r["valid"] == 0),
               "results": RESULTS}
    path = os.getenv("ARK_LLM_RELIABILITY_OUT")
    if path:
        Path(path).write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "results"}))
    assert STATE["calls"] <= BUDGET
