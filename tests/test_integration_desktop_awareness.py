"""
Real, end-to-end integration test for the eighth real tool,
list_open_applications, which wraps the EXISTING, unmodified
app/desktop_awareness.py's list_open_applications() -- pywin32's raw
Win32 API, no new dependency.

Proves, over real HTTP against the real production wiring:
  1. list_open_applications is capability DESKTOP_READ -- a NEW
     capability this task adds to PermissionPolicy.default()'s
     approval_required_capabilities (see permission_engine.py) -- so it
     genuinely pauses at WAITING_FOR_APPROVAL (ASK), not ALLOW, and
     reports risk_level MEDIUM.
  2. Approve -> resume -> real window data comes back: the actual titles
     and processes visible on THIS machine's real desktop right now, not
     mocked or reimplemented.

Built in-process (real TestClient, real ASGI routing, real business
logic -- same methodology as every prior tool's integration test) so a
real pass-through spy can be attached to
desktop_awareness.list_open_applications() itself, proving exactly what
was called and confirming the function wasn't duplicated or reimplemented.

The real static "cannot act on any window" proof lives in a SEPARATE,
non-integration file (tests/test_desktop_awareness_no_act_capability.py)
-- that check is free and deterministic, so it runs in the fast suite on
every `pytest` invocation, not gated behind --run-integration.

Marked @pytest.mark.integration: costs one real planning LLM call (plus
verification) -- the tool itself makes no LLM call and no external API
call, but task planning always does.

Run with: pytest --run-integration tests/test_integration_desktop_awareness.py
"""

import sys

import pytest
from fastapi import FastAPI

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from starlette.testclient import TestClient

from app.tool_registry import ToolRegistry, build_list_open_applications_tool
from app.permission_engine import PermissionEngine, PermissionPolicy
from app.execution_boundary import ExecutionBoundary
from app.agent_runtime import AgentRuntime
from app.approval_manager import ApprovalManager
from app.local_agent import LocalAgentHost, HostConfig
from app.agent_communication import create_agent_api_router
from app import desktop_awareness

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(sys.platform != "win32", reason="list_open_applications is Windows-only (pywin32)"),
]

_PLANNING_REFUSAL_SIGNATURE = "Generated plan is missing 'steps'"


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
def desktop_awareness_stack():
    """Builds the real production stack in-process (same construction as api/main.py) so a real spy can be attached."""
    registry = ToolRegistry()
    registry.register(build_list_open_applications_tool())
    assert registry.has("list_open_applications")

    approval_manager = ApprovalManager()
    engine = PermissionEngine(PermissionPolicy.default(), approval_manager=approval_manager)
    boundary = ExecutionBoundary(registry, engine, approval_manager=approval_manager)
    runtime = AgentRuntime(boundary, registry, approval_manager=approval_manager)
    host = LocalAgentHost(runtime, config=HostConfig(), approval_manager=approval_manager)
    host.start()

    app = FastAPI()
    app.include_router(create_agent_api_router(host))
    client = TestClient(app)

    # Real pass-through spy on desktop_awareness's OWN, unmodified
    # function -- confirms exactly what was called and that it wasn't
    # duplicated or reimplemented.
    calls = []
    real_list_open_applications = desktop_awareness.list_open_applications

    def _spy_list_open_applications(*args, **kwargs):
        result = real_list_open_applications(*args, **kwargs)
        calls.append(result)
        return result

    desktop_awareness.list_open_applications = _spy_list_open_applications

    try:
        yield {"client": client, "calls": calls}
    finally:
        desktop_awareness.list_open_applications = real_list_open_applications


def test_list_open_applications_allow_path_returns_real_window_data_after_approval(desktop_awareness_stack):
    client = desktop_awareness_stack["client"]
    calls = desktop_awareness_stack["calls"]

    # ── 1. Submit a task requiring list_open_applications ─────────────
    task_data = _submit_task_with_retry(
        client, {"goal": "Use the list_open_applications tool to see what applications are currently open."}
    )
    print("\n=== 1. POST /api/v1/agent/tasks -> real response ===")
    print(task_data)

    # ── 2. Genuinely pauses at WAITING_FOR_APPROVAL (ASK, not ALLOW),
    # real MEDIUM risk_level ────────────────────────────────────────
    assert task_data["status"] == "waiting_for_approval", task_data
    task_id = task_data["task_id"]
    approval_id = task_data["pending_approval_id"]
    assert approval_id

    approvals_resp = client.get("/api/v1/agent/approvals", params={"task_id": task_id})
    approval = [a for a in approvals_resp.json() if a["approval_id"] == approval_id][0]
    print("\n=== Real pending approval ===")
    print(approval)
    assert approval["tool_name"] == "list_open_applications"
    assert approval["capability"] == "desktop.read"
    assert approval["risk_level"] == "medium"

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

    # ── 5. Real spy confirms desktop_awareness's own function was
    # genuinely called, with real results (not mocked) ────────────────
    assert calls, "desktop_awareness.list_open_applications was never actually invoked"
    real_result = calls[0]
    print("\n=== REAL WINDOW DATA (this machine's actual live desktop) ===")
    for w in real_result["windows"]:
        print(f"  pid={w['pid']:<8} process={w['process_name']:<30} title={w['title']!r}")
    print(f"\nTotal: {real_result['count']}")

    assert isinstance(real_result["windows"], list)
    assert real_result["count"] == len(real_result["windows"])
    # A real desktop running this test has at least one visible window
    # (at minimum, whatever's running this test session).
    assert real_result["count"] > 0, "expected at least one real visible window on this machine"
    for w in real_result["windows"]:
        assert isinstance(w["title"], str) and w["title"].strip() != ""
        assert isinstance(w["process_name"], str) and w["process_name"] != ""
        assert isinstance(w["pid"], int) and w["pid"] > 0

    # ── 6. The actual structured tool output carried through the task
    # result intact -- not a summary or reformatting ─────────────────
    observation = resumed_task["result"]["observations"][-1]
    assert observation["success"] is True
    tool_output = observation["output"]
    assert tool_output["count"] == real_result["count"]
    assert tool_output["windows"] == real_result["windows"]
