"""
Real, measured before/after latency for the "make simple requests feel
instant" task: timer request with approval, document Q&A, web search,
and time-to-first-token. Writes eval/results/latency_before_after.jsonl
(one record per real call, resumable/append-only like eval/
run_latency_pass.py's own convention) and prints a median/p95 summary.

HOW "BEFORE" IS REPRODUCED, stated plainly (this script does not check
out old code):

  - Timer request with approval (items 1+2 -- tier routing / fast path):
    measured IN-PROCESS (no HTTP, no running backend needed) by calling
    the real AgentRuntime._create_plan("set a timer for 10 minutes")
    directly against a real ToolRegistry/ExecutionBoundary/
    PermissionEngine and the REAL model gateway (a real Groq call) --
    "before" sets ARK_FAST_PATH_ENABLED=0 for the duration of that one
    call (forcing the full planning LLM call, exactly pre-item-2
    behavior), "after" leaves it at its default (on).

  - Document Q&A / web search / general chat (item 3 -- streaming):
    streaming doesn't reduce total compute -- it reduces time-to-first-
    visible-content. "Before" time-to-first-token is therefore measured
    as the EXISTING non-streaming POST /api/v1/chat endpoint's total
    completion time (nothing was visible until the full response
    arrived, so first-token time == total time). "After" is measured via
    the new POST /api/v1/chat/stream endpoint's real wall-clock time to
    the first "token" SSE event, AND its total completion time (to show
    total compute is unchanged -- streaming is a perceived-latency win,
    not a total-latency win, and this script says so with real numbers
    rather than implying otherwise).

Requires a real backend already running on localhost:8000 (this script
does not start one) with GROQ_API_KEY configured. Live Groq calls are
intentionally kept to a handful per category (ROUNDS below).
"""

import json
import os
import sys
import time

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _PROJECT_ROOT)

RESULTS_PATH = os.path.join(_PROJECT_ROOT, "eval", "results", "latency_before_after.jsonl")
BACKEND_URL = "http://localhost:8000"
ROUNDS = 3  # "a handful" per category/condition, real live Groq calls


def _append(record: dict) -> None:
    os.makedirs(os.path.dirname(RESULTS_PATH), exist_ok=True)
    with open(RESULTS_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


def _percentile(values, pct):
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(round((pct / 100.0) * (len(ordered) - 1))))
    return ordered[idx]


# ---------------------------------------------------------------------------
# Category 1: timer request with approval (items 1+2, in-process)
# ---------------------------------------------------------------------------
def measure_timer_with_approval():
    from app.tool_registry import ToolRegistry, register_default_tools
    from app.permission_engine import PermissionEngine, PermissionPolicy
    from app.execution_boundary import ExecutionBoundary
    from app.approval_manager import ApprovalManager
    from app.agent_runtime import AgentRuntime, AgentLimits

    goal = "set a timer for 10 minutes"

    def _one_run():
        registry = ToolRegistry()
        register_default_tools(registry)
        engine = PermissionEngine(policy=PermissionPolicy.default())
        approvals = ApprovalManager()
        boundary = ExecutionBoundary(registry, engine, approval_manager=approvals)
        runtime = AgentRuntime(boundary, registry, limits=AgentLimits(max_replans=0), approval_manager=approvals)
        t0 = time.perf_counter()
        plan = runtime._create_plan(goal)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        return elapsed_ms, plan.steps[0].tool_name if plan.steps else None

    results = {"before": [], "after": []}
    old_fast_path = os.environ.get("ARK_FAST_PATH_ENABLED")

    print("[latency_before_after] Timer+approval BEFORE (fast path forced off)...")
    os.environ["ARK_FAST_PATH_ENABLED"] = "0"
    for i in range(ROUNDS):
        elapsed_ms, tool_name = _one_run()
        results["before"].append(elapsed_ms)
        _append({"category": "timer_with_approval", "condition": "before", "round": i, "latency_ms": round(elapsed_ms, 2), "tool_name": tool_name})
        print(f"  round {i+1}/{ROUNDS}: {elapsed_ms:.1f}ms (tool={tool_name})")

    print("[latency_before_after] Timer+approval AFTER (fast path on, default)...")
    if old_fast_path is None:
        os.environ.pop("ARK_FAST_PATH_ENABLED", None)
    else:
        os.environ["ARK_FAST_PATH_ENABLED"] = old_fast_path
    for i in range(ROUNDS):
        elapsed_ms, tool_name = _one_run()
        results["after"].append(elapsed_ms)
        _append({"category": "timer_with_approval", "condition": "after", "round": i, "latency_ms": round(elapsed_ms, 2), "tool_name": tool_name})
        print(f"  round {i+1}/{ROUNDS}: {elapsed_ms:.1f}ms (tool={tool_name})")

    return results


# ---------------------------------------------------------------------------
# Categories 2-4: document Q&A / web search / general chat (item 3, HTTP)
# ---------------------------------------------------------------------------
def _measure_non_streaming_total(message: str) -> float:
    import requests
    t0 = time.perf_counter()
    r = requests.post(f"{BACKEND_URL}/api/v1/chat", json={"message": message}, timeout=120)
    r.raise_for_status()
    return (time.perf_counter() - t0) * 1000


def _measure_streaming_first_token_and_total(message: str):
    import requests
    t0 = time.perf_counter()
    first_token_ms = None
    with requests.post(f"{BACKEND_URL}/api/v1/chat/stream", json={"message": message}, stream=True, timeout=120) as r:
        r.raise_for_status()
        current_event = None
        for raw_line in r.iter_lines(decode_unicode=True):
            if raw_line is None:
                continue
            line = raw_line.strip()
            if line.startswith("event:"):
                current_event = line[len("event:"):].strip()
            elif line.startswith("data:") and current_event == "token" and first_token_ms is None:
                first_token_ms = (time.perf_counter() - t0) * 1000
            elif current_event == "complete":
                break
    total_ms = (time.perf_counter() - t0) * 1000
    return first_token_ms, total_ms


def measure_category(category: str, message: str):
    print(f"[latency_before_after] {category} BEFORE (non-streaming /api/v1/chat)...")
    before_totals = []
    for i in range(ROUNDS):
        total_ms = _measure_non_streaming_total(message)
        before_totals.append(total_ms)
        _append({"category": category, "condition": "before", "round": i, "time_to_first_token_ms": round(total_ms, 2), "total_ms": round(total_ms, 2)})
        print(f"  round {i+1}/{ROUNDS}: total={total_ms:.0f}ms (= time-to-first-token, nothing streamed before)")

    print(f"[latency_before_after] {category} AFTER (streaming /api/v1/chat/stream)...")
    after_first = []
    after_totals = []
    for i in range(ROUNDS):
        first_ms, total_ms = _measure_streaming_first_token_and_total(message)
        if first_ms is not None:
            after_first.append(first_ms)
        after_totals.append(total_ms)
        _append({"category": category, "condition": "after", "round": i, "time_to_first_token_ms": round(first_ms, 2) if first_ms else None, "total_ms": round(total_ms, 2)})
        print(f"  round {i+1}/{ROUNDS}: first_token={first_ms:.0f}ms total={total_ms:.0f}ms" if first_ms else f"  round {i+1}/{ROUNDS}: no token event seen, total={total_ms:.0f}ms")

    return {"before_total": before_totals, "after_first_token": after_first, "after_total": after_totals}


def main():
    try:
        import requests
        requests.get(f"{BACKEND_URL}/health", timeout=3)
    except Exception as e:
        print(f"[latency_before_after] Backend not reachable at {BACKEND_URL} ({type(e).__name__}: {e}) -- start it first.")
        return

    all_results = {}
    all_results["timer_with_approval"] = measure_timer_with_approval()
    all_results["document_qa"] = measure_category("document_qa", "what does the document say about the architecture")
    all_results["web_search"] = measure_category("web_search", "what is today's top technology news headline")
    all_results["general_chat"] = measure_category("general_chat", "what is the capital of France")

    print("\n[latency_before_after] Summary (median / p95):")
    for category, data in all_results.items():
        for key, values in data.items():
            values = [v for v in values if v is not None]
            if not values:
                continue
            median = _percentile(values, 50)
            p95 = _percentile(values, 95)
            print(f"  {category}.{key}: n={len(values)} median={median:.0f}ms p95={p95:.0f}ms")

    print(f"\n[latency_before_after] Raw records appended to {RESULTS_PATH}")


if __name__ == "__main__":
    main()
