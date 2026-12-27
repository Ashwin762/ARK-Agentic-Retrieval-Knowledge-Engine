"""
End-to-End Integration and Flow Tests for ARK Permission Approval — Phase 0.8.

Verifies:
  1. PermissionEngine policy evaluation with ApprovalManager (ALLOW, ASK, DENY).
  2. Policy DENY invariance (human consent can NEVER override policy DENY).
  3. Strict rejection of Boolean bypasses (context["approved"] = True is ignored).
  4. Action identity binding (task_id, tool_name, capability, risk_level, arguments).
  5. ExecutionBoundary atomic single-use consumption and replay protection.
  6. AgentRuntime WAITING_FOR_APPROVAL state, trace events, and resume() lifecycle.
  7. LocalAgentHost task state tracking, host events, resume_task(), and cancel_task().
  8. Control Plane REST API (/api/v1/agent/approvals, resume, cancel) and security controls.
"""

import json
from typing import Any, Dict, List
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.tool_registry import (
    ToolRegistry,
    ToolDefinition,
    NativeTool,
    ToolResult,
    RiskLevel,
    Capabilities,
)
from app.permission_engine import (
    PermissionEngine,
    PermissionPolicy,
    Decision,
    PermissionDecision,
)
from app.approval_manager import (
    ApprovalManager,
    ApprovalStatus,
)
from app.execution_boundary import ExecutionBoundary, ExecutionResult
from app.agent_runtime import (
    AgentRuntime,
    AgentStatus,
    AgentStep,
    AgentPlan,
)
from app.local_agent import (
    LocalAgentHost,
    HostConfig,
    HostStatus,
    LocalTaskStatus,
    HostEventType,
)
from app.agent_communication import (
    create_agent_api_router,
    DirectAgentClient,
    HttpAgentClient,
    AuthenticationError,
    SecurityViolationError,
)


# =============================================================================
# Test Fixtures & Mock LLM
# =============================================================================

class MockLLM:
    """Mock LLM returning deterministic JSON plans for testing."""
    def __init__(self, plan_json: Dict[str, Any]):
        self.plan_json = plan_json
        self.call_count = 0

    def invoke(self, messages):
        self.call_count += 1
        class MockResponse:
            def __init__(self, text):
                self.content = text
        return MockResponse(json.dumps(self.plan_json))


@pytest.fixture
def clean_registry():
    reg = ToolRegistry()
    def sample_tool(args: Dict[str, Any]) -> str:
        db_name = args.get("db_name", "unknown")
        return f"Database '{db_name}' deleted."

    tool_def = ToolDefinition(
        name="delete_db",
        description="Deletes a database",
        input_schema={
            "type": "object",
            "properties": {"db_name": {"type": "string"}},
            "required": ["db_name"],
        },
        capability="db_delete",
        risk_level=RiskLevel.HIGH,
    )
    reg.register(NativeTool(tool_def, handler=sample_tool))
    return reg


@pytest.fixture
def permission_stack(clean_registry):
    mgr = ApprovalManager()
    policy = PermissionPolicy(
        allowed_capabilities={"fs_read"},
        approval_required_capabilities={"db_delete"},
        denied_capabilities={"system_admin"},
        max_auto_allow_risk=RiskLevel.LOW,
    )
    engine = PermissionEngine(policy=policy, approval_manager=mgr)
    boundary = ExecutionBoundary(registry=clean_registry, permission_engine=engine, approval_manager=mgr)
    return mgr, engine, boundary, clean_registry


# =============================================================================
# 1. Permission Engine & Invariant Tests
# =============================================================================

def test_permission_engine_eval_with_approval(permission_stack):
    mgr, engine, boundary, reg = permission_stack

    tool_def = reg.get("delete_db").definition
    args = {"db_name": "production"}

    # 1. Without approval -> Decision is ASK
    d1 = engine.evaluate(tool_def, arguments=args, context={"task_id": "t1"})
    assert d1.decision == Decision.ASK
    assert d1.is_allowed is False

    # 2. Boolean bypass attempt -> Still Decision is ASK (boolean bypass rejected)
    d_fake = engine.evaluate(tool_def, arguments=args, context={"task_id": "t1", "approved": True})
    assert d_fake.decision == Decision.ASK
    assert d_fake.is_allowed is False

    # 3. Create and approve valid ApprovalRequest
    req = mgr.create_request(
        task_id="t1",
        tool_name="delete_db",
        capability="db_delete",
        risk_level=RiskLevel.HIGH,
        arguments=args,
        reason="Need db delete",
    )
    mgr.approve(req.approval_id)

    # 4. Evaluate with valid approval_id -> Decision is ALLOW
    d2 = engine.evaluate(
        tool_def,
        arguments=args,
        context={"task_id": "t1", "approval_id": req.approval_id},
    )
    assert d2.decision == Decision.ALLOW
    assert d2.is_allowed is True


def test_permission_engine_deny_invariant(clean_registry):
    """Verify that policy DENY can NEVER be overridden by user approval."""
    mgr = ApprovalManager()
    # Hard policy DENY for db_delete
    policy = PermissionPolicy(
        denied_capabilities={"db_delete"},
    )
    engine = PermissionEngine(policy=policy, approval_manager=mgr)

    tool_def = clean_registry.get("delete_db").definition
    args = {"db_name": "prod_users"}

    # Create and approve an approval request
    req = mgr.create_request(
        task_id="t_deny",
        tool_name="delete_db",
        capability="db_delete",
        risk_level=RiskLevel.HIGH,
        arguments=args,
        reason="User tried to force approval",
    )
    mgr.approve(req.approval_id)

    # Evaluate with approval_id -> MUST STILL BE DENIED
    decision = engine.evaluate(
        tool_def,
        arguments=args,
        context={"task_id": "t_deny", "approval_id": req.approval_id},
    )
    assert decision.decision == Decision.DENY
    assert decision.is_denied is True
    assert decision.is_allowed is False
    assert "explicitly denied by policy" in decision.reason


# =============================================================================
# 2. Execution Boundary Atomic Single-Use Consumption Tests
# =============================================================================

def test_execution_boundary_single_use_consumption(permission_stack):
    mgr, engine, boundary, reg = permission_stack

    args = {"db_name": "test_db"}
    req = mgr.create_request(
        task_id="t_boundary",
        tool_name="delete_db",
        capability="db_delete",
        risk_level=RiskLevel.HIGH,
        arguments=args,
        reason="Test execution",
    )
    mgr.approve(req.approval_id)

    # 1. First execution succeeds and atomically consumes approval
    res1 = boundary.execute(
        tool_name="delete_db",
        arguments=args,
        context={"task_id": "t_boundary", "approval_id": req.approval_id},
    )
    assert res1.success is True
    assert "Database 'test_db' deleted" in str(res1.output)

    # Check manager state is CONSUMED
    stored_req = mgr.get_request(req.approval_id)
    assert stored_req.status == ApprovalStatus.CONSUMED

    # 2. Replay execution with SAME approval_id MUST FAIL at execution boundary
    res2 = boundary.execute(
        tool_name="delete_db",
        arguments=args,
        context={"task_id": "t_boundary", "approval_id": req.approval_id},
    )
    assert res2.success is False
    assert "already been consumed" in str(res2.error).lower()


# =============================================================================
# 3. Agent Runtime WAITING_FOR_APPROVAL & Resume Lifecycle Tests
# =============================================================================

def test_agent_runtime_waiting_for_approval_and_resume(permission_stack):
    mgr, engine, boundary, reg = permission_stack

    plan_data = {
        "summary": "Delete db",
        "steps": [
            {
                "step_id": "s1",
                "description": "Delete database users",
                "tool_name": "delete_db",
                "arguments": {"db_name": "users"},
            }
        ],
    }

    runtime = AgentRuntime(
        execution_boundary=boundary,
        tool_registry=reg,
        llm=MockLLM(plan_data),
        approval_manager=mgr,
    )

    # Run initial task -> must transition to WAITING_FOR_APPROVAL
    res = runtime.run(
        goal="Delete the database users",
        task_id="task_rt_1",
    )

    assert res.status == AgentStatus.WAITING_FOR_APPROVAL
    assert res.steps_count == 1
    assert "awaiting human approval" in (res.failure_reason or "").lower()

    # Find the created pending approval
    pending = mgr.list_requests(task_id="task_rt_1", status="pending")
    assert len(pending) == 1
    appr_req = pending[0]
    assert appr_req.tool_name == "delete_db"

    # Approve request
    mgr.approve(appr_req.approval_id, reason="Admin approved deletion")

    # Resume runtime execution
    res_resume = runtime.resume(
        task_id="task_rt_1",
        approval_id=appr_req.approval_id,
        goal="Delete the database users",
        plan=res.plan,
        observations=res.observations,
        trace=res.trace,
        tool_calls_count=res.tool_calls_count,
        steps_count=res.steps_count,
        replans_count=res.replans_count,
    )

    assert res_resume.status == AgentStatus.COMPLETED
    assert res_resume.tool_calls_count == 2
    assert any("Database 'users' deleted" in str(o.output) for o in res_resume.observations)


def test_agent_runtime_deny_and_cancel_flow(permission_stack):
    mgr, engine, boundary, reg = permission_stack

    plan_data = {
        "summary": "Delete db",
        "steps": [
            {
                "step_id": "s1",
                "description": "Delete db",
                "tool_name": "delete_db",
                "arguments": {"db_name": "test"},
            }
        ],
    }

    runtime = AgentRuntime(
        execution_boundary=boundary,
        tool_registry=reg,
        llm=MockLLM(plan_data),
        approval_manager=mgr,
    )

    # Run -> WAITING_FOR_APPROVAL
    res = runtime.run(goal="Delete db", task_id="task_rt_deny")
    assert res.status == AgentStatus.WAITING_FOR_APPROVAL

    pending = mgr.list_requests(task_id="task_rt_deny", status="pending")
    assert len(pending) == 1
    appr_req = pending[0]

    # User denies approval
    mgr.deny(appr_req.approval_id, reason="Denied by security policy")

    # If runtime resume is attempted with denied approval, it fails with AgentStatus.FAILED
    res_denied = runtime.resume(
        task_id="task_rt_deny",
        approval_id=appr_req.approval_id,
        goal="Delete db",
        plan=res.plan,
    )
    assert res_denied.status == AgentStatus.FAILED
    assert "denied" in (res_denied.failure_reason or "").lower()


# =============================================================================
# 4. Local Agent Host End-to-End Tests
# =============================================================================

def test_local_agent_host_approval_flow(permission_stack):
    mgr, engine, boundary, reg = permission_stack

    plan_data = {
        "summary": "Delete db",
        "steps": [
            {
                "step_id": "s1",
                "description": "Delete database users",
                "tool_name": "delete_db",
                "arguments": {"db_name": "users"},
            }
        ],
    }

    runtime = AgentRuntime(
        execution_boundary=boundary,
        tool_registry=reg,
        llm=MockLLM(plan_data),
        approval_manager=mgr,
    )

    host = LocalAgentHost(
        agent_runtime=runtime,
        config=HostConfig(host="127.0.0.1", port=8765),
        approval_manager=mgr,
    )
    host.start()

    # Submit task requiring ASK
    task = host.submit_task(goal="Delete database users", task_id="task_host_1")
    assert task.status == LocalTaskStatus.WAITING_FOR_APPROVAL
    assert task.pending_approval_id is not None

    # Check host events for APPROVAL_REQUESTED
    events = host.get_events(task_id="task_host_1")
    event_types = [e.event_type for e in events]
    assert HostEventType.APPROVAL_REQUESTED.value in event_types

    # Approve through ApprovalManager
    mgr.approve(task.pending_approval_id, reason="Host consent test")

    # Resume task through host
    resumed_task = host.resume_task(task_id="task_host_1", approval_id=task.pending_approval_id)
    assert resumed_task.status == LocalTaskStatus.COMPLETED
    assert resumed_task.result.status == AgentStatus.COMPLETED

    host.stop()


def test_local_agent_host_cancel_flow(permission_stack):
    mgr, engine, boundary, reg = permission_stack

    plan_data = {
        "summary": "Delete db",
        "steps": [
            {
                "step_id": "s1",
                "description": "Delete database users",
                "tool_name": "delete_db",
                "arguments": {"db_name": "users"},
            }
        ],
    }

    runtime = AgentRuntime(
        execution_boundary=boundary,
        tool_registry=reg,
        llm=MockLLM(plan_data),
        approval_manager=mgr,
    )

    host = LocalAgentHost(agent_runtime=runtime, approval_manager=mgr)
    host.start()

    task = host.submit_task(goal="Delete database users", task_id="task_host_cancel")
    assert task.status == LocalTaskStatus.WAITING_FOR_APPROVAL
    appr_id = task.pending_approval_id

    # Cancel task
    cancelled_task = host.cancel_task("task_host_cancel", reason="User decided not to run")
    assert cancelled_task.status == LocalTaskStatus.STOPPED
    assert cancelled_task.pending_approval_id is None

    # Associated approval request was also cancelled
    appr_req = mgr.get_request(appr_id)
    assert appr_req.status == ApprovalStatus.CANCELLED

    host.stop()


# =============================================================================
# 5. Control Plane REST API & Client Tests
# =============================================================================

def test_control_plane_api_approval_endpoints(permission_stack, click_proof_key):
    mgr, engine, boundary, reg = permission_stack

    plan_data = {
        "summary": "Delete db",
        "steps": [
            {
                "step_id": "s1",
                "description": "Delete database users",
                "tool_name": "delete_db",
                "arguments": {"db_name": "users"},
            }
        ],
    }

    runtime = AgentRuntime(
        execution_boundary=boundary,
        tool_registry=reg,
        llm=MockLLM(plan_data),
        approval_manager=mgr,
    )

    host = LocalAgentHost(
        agent_runtime=runtime,
        config=HostConfig(host="127.0.0.1", port=8765, auth_token="secret_token_123"),
        approval_manager=mgr,
    )
    host.start()

    app = FastAPI()
    router = create_agent_api_router(host=host)
    app.include_router(router)
    client = TestClient(app)

    # 1. Unauthenticated request -> 401
    r_unauth = client.get("/api/v1/agent/approvals")
    assert r_unauth.status_code == 401

    headers = {"X-ARK-Agent-Token": "secret_token_123"}

    # 2. Submit task requiring approval
    r_sub = client.post(
        "/api/v1/agent/tasks",
        json={"goal": "Delete database users", "task_id": "api_task_1"},
        headers=headers,
    )
    assert r_sub.status_code == 200
    sub_data = r_sub.json()
    assert sub_data["status"] == "waiting_for_approval"
    appr_id = sub_data["pending_approval_id"]

    # 3. List approvals
    r_list = client.get("/api/v1/agent/approvals?status=pending", headers=headers)
    assert r_list.status_code == 200
    approvals = r_list.json()
    assert len(approvals) == 1
    assert approvals[0]["approval_id"] == appr_id

    # 4. Get approval by ID
    r_get = client.get(f"/api/v1/agent/approvals/{appr_id}", headers=headers)
    assert r_get.status_code == 200
    assert r_get.json()["action_hash"] is not None

    # 5. Approve request
    r_appr = client.post(
        f"/api/v1/agent/approvals/{appr_id}/approve",
        json=click_proof_key(appr_id, "Approved via REST API"),
        headers=headers,
    )
    assert r_appr.status_code == 200
    assert r_appr.json()["status"] == "approved"

    # 6. Resume task
    r_resume = client.post(
        "/api/v1/agent/tasks/api_task_1/resume",
        json={"approval_id": appr_id},
        headers=headers,
    )
    assert r_resume.status_code == 200
    resume_data = r_resume.json()
    assert resume_data["status"] == "completed"

    host.stop()


def test_http_agent_client_and_direct_client(permission_stack):
    mgr, engine, boundary, reg = permission_stack

    plan_data = {
        "summary": "Test",
        "steps": [],
    }

    runtime = AgentRuntime(
        execution_boundary=boundary,
        tool_registry=reg,
        llm=MockLLM(plan_data),
        approval_manager=mgr,
    )
    host = LocalAgentHost(agent_runtime=runtime, approval_manager=mgr)
    host.start()

    direct_client = DirectAgentClient(host)
    status = direct_client.get_status()
    assert status["is_running"] is True

    # Test HttpAgentClient loopback restriction
    with pytest.raises(SecurityViolationError):
        HttpAgentClient(base_url="http://external-hacker.com:8765")

    host.stop()
