"""
Real, end-to-end integration test for the sixth real tool, analyze_codebase,
which wraps the EXISTING, already-working app/code_analysis.py's
run_codebase_analysis() -- the same MCP-filesystem + LLM orchestration
already demoed in the Streamlit UI's "Codebase Analysis" tab, unmodified
and un-duplicated here.

Proves, over real HTTP against the real production wiring:
  1. analyze_codebase is capability CODE_ANALYZE -- already an
     approval_required capability in PermissionPolicy.default() before
     this tool ever existed (no policy change needed) -- so it genuinely
     pauses at WAITING_FOR_APPROVAL (ASK, not ALLOW).
  2. Approve -> resume -> the real pipeline runs: a real MCP filesystem
     connection lists and reads real .py files from ARK's sandbox, and a
     real LLM call produces a real, substantive analysis -- not mocked,
     not a canned string.

Built in-process (real TestClient, real ASGI routing, real business
logic -- same methodology as every prior tool's integration test) so a
real pass-through spy can be attached to
code_analysis.run_codebase_analysis() itself, proving code_analysis.py's
real function was genuinely called (not duplicated or reimplemented).

mcp_sandbox/sample_app.py (added alongside this tool) is a small,
deliberately flawed real Python file -- hardcoded API key, string-
concatenated SQL, eval() on environment data -- so a real "identify
security risks" analysis has genuine, concrete substance to find,
letting this test assert on real analysis content instead of just
"some text came back".

Marked @pytest.mark.integration: costs real Groq LLM calls (planning +
verification + the analysis call itself) and spawns a real `npx` MCP
filesystem subprocess. Requires Node/npx on PATH.
"""

import shutil
import subprocess
import sys

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from app.tool_registry import ToolRegistry, build_analyze_codebase_tool
from app.permission_engine import PermissionEngine, PermissionPolicy
from app.execution_boundary import ExecutionBoundary
from app.agent_runtime import AgentRuntime
from app.approval_manager import ApprovalManager
from app.local_agent import LocalAgentHost, HostConfig
from app.agent_communication import create_agent_api_router
from app import code_analysis

pytestmark = pytest.mark.integration

_PLANNING_REFUSAL_SIGNATURE = "Generated plan is missing 'steps'"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _npx_available() -> bool:
    npx_path = shutil.which("npx") or shutil.which("npx.cmd")
    if not npx_path:
        return False
    try:
        subprocess.run([npx_path, "--version"], capture_output=True, timeout=15)
        return True
    except Exception:
        return False


def _submit_task_with_retry(client: TestClient, payload: dict, max_attempts: int = 5) -> dict:
    """Retries ONLY on the real planning LLM's own occasional refusal to produce a plan at all -- never on ARK's own logic."""
    last_data = None
    for attempt in range(max_attempts):
        resp = client.post("/api/v1/agent/tasks", json=payload)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        if _PLANNING_REFUSAL_SIGNATURE not in (data.get("error") or ""):
            return data
        last_data = data
        print(f"  (planning LLM declined on attempt {attempt + 1}/{max_attempts}, retrying with a real new call...)")
    pytest.fail(f"Real planning LLM refused to produce a plan {max_attempts} times in a row: {last_data}")


@pytest.fixture
def analyze_codebase_stack():
    """Builds the real production stack in-process (same construction as api/main.py) so a real spy can be attached."""
    if not _npx_available():
        pytest.skip("npx/Node.js not found on PATH.")

    registry = ToolRegistry()
    registry.register(build_analyze_codebase_tool())
    assert registry.has("analyze_codebase")

    approval_manager = ApprovalManager()
    engine = PermissionEngine(PermissionPolicy.default(), approval_manager=approval_manager)
    boundary = ExecutionBoundary(registry, engine, approval_manager=approval_manager)
    runtime = AgentRuntime(boundary, registry, approval_manager=approval_manager)
    host = LocalAgentHost(runtime, config=HostConfig(), approval_manager=approval_manager)
    host.start()

    app = FastAPI()
    app.include_router(create_agent_api_router(host))
    client = TestClient(app)

    # Real pass-through spy on code_analysis's OWN, unmodified function --
    # confirms it was genuinely called (and with what), not duplicated.
    calls = []
    real_run_codebase_analysis = code_analysis.run_codebase_analysis

    async def _spy_run_codebase_analysis(target_dir, focus, *args, **kwargs):
        result = await real_run_codebase_analysis(target_dir, focus, *args, **kwargs)
        calls.append({"target_dir": target_dir, "focus": focus, "result": result})
        return result

    code_analysis.run_codebase_analysis = _spy_run_codebase_analysis

    try:
        yield {"client": client, "calls": calls}
    finally:
        code_analysis.run_codebase_analysis = real_run_codebase_analysis


def test_analyze_codebase_allow_path_returns_real_security_analysis_after_approval(analyze_codebase_stack):
    client = analyze_codebase_stack["client"]
    calls = analyze_codebase_stack["calls"]

    # ── 1. Submit a task requiring analyze_codebase ──────────────────
    task_data = _submit_task_with_retry(
        client,
        {"goal": "Use the analyze_codebase tool to identify potential security risks in the sandbox code."},
    )
    print("\n=== 1. POST /api/v1/agent/tasks -> real response ===")
    print(task_data)

    # ── 2. Genuinely pauses at WAITING_FOR_APPROVAL (ASK, not ALLOW) ─
    assert task_data["status"] == "waiting_for_approval", task_data
    task_id = task_data["task_id"]
    approval_id = task_data["pending_approval_id"]
    assert approval_id

    approvals_resp = client.get("/api/v1/agent/approvals", params={"task_id": task_id})
    approval = [a for a in approvals_resp.json() if a["approval_id"] == approval_id][0]
    print("\n=== Real pending approval ===")
    print(approval)
    assert approval["tool_name"] == "analyze_codebase"
    assert approval["capability"] == "code.analyze"
    assert approval["risk_level"] == "low"

    # ── 3. Approve ───────────────────────────────────────────────
    approve_resp = client.post(
        f"/api/v1/agent/approvals/{approval_id}/approve", json={"reason": "integration test approval"}
    )
    assert approve_resp.status_code == 200, approve_resp.text
    assert approve_resp.json()["status"] == "approved"

    # ── 4. Resume ────────────────────────────────────────────────
    resume_resp = client.post(f"/api/v1/agent/tasks/{task_id}/resume", json={"approval_id": approval_id})
    assert resume_resp.status_code == 200, resume_resp.text
    resumed_task = resume_resp.json()
    print("\n=== 4. POST /tasks/{id}/resume -> real response ===")
    print(resumed_task)
    assert resumed_task["status"] == "completed", (
        f"expected completed, got {resumed_task['status']!r}: {resumed_task.get('error')}"
    )

    # ── 5. code_analysis.run_codebase_analysis() was genuinely called ───
    assert calls, "code_analysis.run_codebase_analysis was never actually invoked"
    real_result = calls[0]["result"]
    print("\n=== Real spy call into code_analysis.run_codebase_analysis ===")
    print({"target_dir": calls[0]["target_dir"], "focus": calls[0]["focus"], "result": real_result})
    assert real_result["success"] is True
    assert "mcp_sandbox" in calls[0]["target_dir"]

    # ── 6. Real, substantive analysis content -- not mocked, not a canned
    # string. The analysis must find at least one of the real, deliberate
    # issues seeded in mcp_sandbox/sample_app.py ──────────────────────────
    analysis_lower = real_result["analysis"].lower()
    print("\n=== 6. Real analysis content ===")
    print(real_result["analysis"][:500] + "...")
    found_real_issue = any(
        marker in analysis_lower
        for marker in ("api_key", "hardcoded", "sql injection", "eval(", "eval ")
    )
    assert found_real_issue, (
        "expected the real analysis to mention at least one of the real, seeded "
        "issues in sample_app.py (hardcoded API key / SQL injection / eval)"
    )

    # ── 7. The actual structured tool output survived intact through the
    # Agent Runtime -- not a summary or reformatting ─────────────────────
    observation = resumed_task["result"]["observations"][-1]
    assert observation["success"] is True
    tool_output = observation["output"]
    assert tool_output["analysis"] == real_result["analysis"]
    assert "security" in tool_output["focus"].lower()
