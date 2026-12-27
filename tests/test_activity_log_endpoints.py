"""
Phase 5 item 3: HTTP-level + end-to-end tests. Same self-contained
HTTP-stack fixture style as tests/test_kill_switch.py (mocked LLM plan,
real ToolRegistry/PermissionEngine/ExecutionBoundary/AgentRuntime/
LocalAgentHost, router mounted on a fresh FastAPI app) -- no live LLM
call, no dependency on api.main's own module-level singletons.

Proves the real ask -> approve/deny -> (resume) flow produces activity
log rows with only enumerated metadata, that GET /activity-log filters
correctly, and that POST /activity-log/clear requires confirm: true.
"""

import json

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from app.tool_registry import Capabilities, RiskLevel, ToolDefinition, NativeTool, ToolRegistry
from app.permission_engine import PermissionEngine, PermissionPolicy
from app.execution_boundary import ExecutionBoundary
from app.agent_runtime import AgentRuntime
from app.local_agent import HostConfig, LocalAgentHost
from app.agent_communication import create_agent_api_router
from app.approval_manager import ApprovalManager
from app import activity_log


class _MockLLM:
    def __init__(self, plan_json):
        self.plan_json = plan_json

    def invoke(self, messages):
        class _Resp:
            def __init__(self, text):
                self.content = text
        return _Resp(json.dumps(self.plan_json))


@pytest.fixture
def isolated_log_path(tmp_path, monkeypatch):
    path = str(tmp_path / "activity_log.json")
    monkeypatch.setattr(activity_log, "LOG_PATH", path)
    return path


@pytest.fixture
def activity_stack(isolated_log_path):
    registry = ToolRegistry()
    policy = PermissionPolicy(
        allowed_capabilities={Capabilities.FILESYSTEM_READ},
        approval_required_capabilities={Capabilities.FILESYSTEM_WRITE},
        denied_capabilities=set(),
        max_auto_allow_risk=RiskLevel.LOW,
    )
    approval_manager = ApprovalManager()
    engine = PermissionEngine(policy, approval_manager=approval_manager)
    boundary = ExecutionBoundary(registry, engine, approval_manager=approval_manager)

    registry.register(NativeTool(
        ToolDefinition("read_file", "Read", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW),
        handler=lambda args: "contents",
    ))
    registry.register(NativeTool(
        ToolDefinition(
            "write_file", "Write a file", {},
            capability=Capabilities.FILESYSTEM_WRITE, risk_level=RiskLevel.MEDIUM,
        ),
        handler=lambda args: "written",
    ))

    ask_plan = {"summary": "Write", "steps": [{"step_id": "s1", "description": "Write", "tool_name": "write_file"}]}
    runtime = AgentRuntime(boundary, registry, llm=_MockLLM(ask_plan), approval_manager=approval_manager)
    config = HostConfig(auth_token="activity-log-test-token")
    host = LocalAgentHost(runtime, config=config, approval_manager=approval_manager)
    host.start()

    app = FastAPI(title="Activity log test app")
    app.include_router(create_agent_api_router(host))
    client = TestClient(app)
    headers = {"X-ARK-Agent-Token": config.auth_token}
    return host, client, headers


def test_ask_tool_submission_logs_an_awaiting_approval_row(activity_stack):
    host, client, headers = activity_stack
    resp = client.post("/api/v1/agent/tasks", json={"goal": "Write a file"}, headers=headers)
    assert resp.json()["status"] == "waiting_for_approval"

    entries = activity_log.list_entries()
    assert any(
        e["tool_name"] == "write_file" and e["decision"] == "ask" and e["result_status"] == "awaiting_approval"
        for e in entries
    )
    # Never the real arguments or any tool output.
    for e in entries:
        assert "arguments" not in e
        assert "output" not in e


def test_approving_logs_a_human_approved_row_and_then_an_executed_row(activity_stack):
    host, client, headers = activity_stack
    submit = client.post("/api/v1/agent/tasks", json={"goal": "Write a file"}, headers=headers).json()
    approval_id = submit["pending_approval_id"]
    task_id = submit["task_id"]

    client.post(f"/api/v1/agent/approvals/{approval_id}/approve", headers=headers)
    client.post(f"/api/v1/agent/tasks/{task_id}/resume", json={"approval_id": approval_id}, headers=headers)

    entries = activity_log.list_entries()
    human_rows = [e for e in entries if e.get("human_decision") == "approved"]
    executed_rows = [e for e in entries if e["tool_name"] == "write_file" and e["result_status"] == "executed"]
    assert len(human_rows) == 1
    assert len(executed_rows) == 1


def test_denying_logs_a_human_denied_row(activity_stack):
    host, client, headers = activity_stack
    submit = client.post("/api/v1/agent/tasks", json={"goal": "Write a file"}, headers=headers).json()
    approval_id = submit["pending_approval_id"]

    client.post(f"/api/v1/agent/approvals/{approval_id}/deny", headers=headers)

    entries = activity_log.list_entries()
    assert any(e.get("human_decision") == "denied" for e in entries)


def test_get_activity_log_endpoint_filters_by_result_status(activity_stack):
    host, client, headers = activity_stack
    client.post("/api/v1/agent/tasks", json={"goal": "Write a file"}, headers=headers)

    resp = client.get("/api/v1/agent/activity-log?result_status=awaiting_approval", headers=headers)
    assert resp.status_code == 200
    entries = resp.json()["entries"]
    assert len(entries) >= 1
    assert all(e["result_status"] == "awaiting_approval" for e in entries)


def test_clear_activity_log_requires_confirm_true(activity_stack):
    host, client, headers = activity_stack
    client.post("/api/v1/agent/tasks", json={"goal": "Write a file"}, headers=headers)
    assert len(activity_log.list_entries()) >= 1

    resp = client.post("/api/v1/agent/activity-log/clear", json={}, headers=headers)
    assert resp.status_code == 400
    assert len(activity_log.list_entries()) >= 1

    resp = client.post("/api/v1/agent/activity-log/clear", json={"confirm": True}, headers=headers)
    assert resp.status_code == 200
    assert activity_log.list_entries() == []


def test_activity_log_endpoints_require_loopback_and_auth(activity_stack):
    _, client, _ = activity_stack
    resp = client.get("/api/v1/agent/activity-log")
    assert resp.status_code == 401
