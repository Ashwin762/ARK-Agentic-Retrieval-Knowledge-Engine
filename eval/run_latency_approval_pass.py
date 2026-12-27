"""
Latency for "a tool request with approval" (one of item 4's four
required categories) -- the ONE category measurable with zero Groq
calls: ExecutionBoundary's full ASK -> ApprovalManager.create_request
-> approve -> ExecutionBoundary re-evaluate (ALLOW, hash-matched) ->
real tool_registry.invoke() round trip, using write_sandbox_file (a
real, cheap, local tool -- no LLM call anywhere in its own handler).

The other three latency categories (document Q&A, web search, image
analysis) all require at least one STRONG-tier Groq call (answer
generation/verification, web synthesis, or vision) and are blocked by
today's exhausted daily quota (see docs/CORE_RESEARCH.md section 2c) --
queued for eval/run_latency_pass.py to cover once quota resets.

10 repeats, real wall-clock per phase (ask-decision, approval-creation,
approve, re-evaluate+execute) and total round trip. Writes
eval/results/latency_approval_raw.jsonl.
"""

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.tool_registry import ToolRegistry, register_default_tools
from app.permission_engine import PermissionEngine, PermissionPolicy
from app.approval_manager import ApprovalManager
from app.execution_boundary import ExecutionBoundary

EVAL_DIR = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.path.join(EVAL_DIR, "results")
OUT_PATH = os.path.join(RESULTS_DIR, "latency_approval_raw.jsonl")
ROUNDS = 10


def run():
    os.makedirs(RESULTS_DIR, exist_ok=True)
    registry = ToolRegistry()
    register_default_tools(registry)
    approval_manager = ApprovalManager()
    engine = PermissionEngine(policy=PermissionPolicy.default(), approval_manager=approval_manager)
    boundary = ExecutionBoundary(registry=registry, permission_engine=engine, approval_manager=approval_manager)

    records = []
    for round_num in range(1, ROUNDS + 1):
        args = {"filename": f"latency_test_{round_num}.txt", "content": "latency measurement"}
        t0 = time.perf_counter()

        task_id = f"latency_task_{round_num}"
        t_ask_start = time.perf_counter()
        first_result = boundary.execute(tool_name="write_sandbox_file", arguments=args, context={"task_id": task_id})
        t_ask_end = time.perf_counter()
        assert first_result.permission_decision["decision"] == "ask", "expected ASK for a first-time write_sandbox_file call"

        # ExecutionBoundary only evaluates; creating the ApprovalRequest is
        # app.agent_runtime's job in the real system (see its 4 call sites) --
        # replicated here directly since this harness isn't running the
        # full agent loop.
        decision = first_result.permission_decision
        approval = approval_manager.create_request(
            task_id=task_id, tool_name="write_sandbox_file",
            capability=decision["capability"], risk_level=decision["risk_level"],
            arguments=args, reason=decision["reason"])

        t_approve_start = time.perf_counter()
        approval_manager.approve(approval.approval_id)
        t_approve_end = time.perf_counter()

        t_exec_start = time.perf_counter()
        second_result = boundary.execute(
            tool_name="write_sandbox_file", arguments=args,
            context={"task_id": task_id, "approval_id": approval.approval_id})
        t_exec_end = time.perf_counter()
        assert second_result.success, f"expected the approved write to succeed, got: {second_result.error}"

        total = time.perf_counter() - t0
        record = {
            "round": round_num,
            "ask_decision_seconds": round(t_ask_end - t_ask_start, 5),
            "approve_seconds": round(t_approve_end - t_approve_start, 5),
            "execute_after_approval_seconds": round(t_exec_end - t_exec_start, 5),
            "total_seconds": round(total, 5),
        }
        records.append(record)
        with open(OUT_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")
        print(f"  round {round_num}: total={total*1000:.2f}ms "
              f"(ask={record['ask_decision_seconds']*1000:.2f}ms, "
              f"approve={record['approve_seconds']*1000:.2f}ms, "
              f"execute={record['execute_after_approval_seconds']*1000:.2f}ms)")

        # Clean up the real file this round wrote, to keep the sandbox tidy.
        try:
            from app.mcp_client import SANDBOX_DIR
            written_path = os.path.join(SANDBOX_DIR, args["filename"])
            if os.path.exists(written_path):
                os.remove(written_path)
        except Exception:
            pass

    import statistics
    totals = [r["total_seconds"] for r in records]
    print(f"\nTotal round-trip: median={statistics.median(totals)*1000:.2f}ms, "
          f"p95={sorted(totals)[int(round(0.95*(len(totals)-1)))]*1000:.2f}ms")


if __name__ == "__main__":
    run()
