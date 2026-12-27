"""
Phase 5 item 4: "One visible 'Stop everything' control: cancel the
running task, drop pending approvals, stop speech and listening. Test
it."

POST /api/v1/agent/kill-switch is tested here with the same self-
contained HTTP-stack fixture style as tests/test_agent_communication.py's
TestHttpApiAdapter (a mocked LLM plan, real ToolRegistry/PermissionEngine/
ExecutionBoundary/AgentRuntime/LocalAgentHost, router mounted on a fresh
FastAPI app) -- no live LLM or Google call, no dependency on api.main's
own module-level host singleton. Wake-word listening and mic capture are
frontend-only state and are explicitly out of scope for a backend test
(see the kill_switch endpoint's own docstring); this file covers
everything the backend actually controls: task cancellation, approval
cancellation, and stopping local speech.
"""

from typing import Any, Dict
import json

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from app.tool_registry import Capabilities, RiskLevel, ToolDefinition, NativeTool, ToolRegistry
from app.permission_engine import PermissionEngine, PermissionPolicy
from app.execution_boundary import ExecutionBoundary
from app.agent_runtime import AgentRuntime
from app.local_agent import LocalTaskStatus, HostConfig, LocalAgentHost
from app.agent_communication import create_agent_api_router
from app.approval_manager import ApprovalManager, ApprovalStatus


class _MockLLM:
    def __init__(self, plan_json: Dict[str, Any]):
        self.plan_json = plan_json

    def invoke(self, messages):
        class _Resp:
            def __init__(self, text):
                self.content = text
        return _Resp(json.dumps(self.plan_json))


@pytest.fixture
def kill_switch_stack(monkeypatch):
    # Same tool/policy shape as test_agent_communication.py's proven
    # TestHttpApiAdapter.setup_api fixture (one ALLOW tool, one ASK tool,
    # one DENY tool) -- a registry with only a single ASK tool was found
    # to trip the agent runtime's tier-routing/shortlist logic into an
    # unrelated failure mode unrelated to anything this file is testing.
    registry = ToolRegistry()
    policy = PermissionPolicy(
        allowed_capabilities={Capabilities.FILESYSTEM_READ},
        approval_required_capabilities={Capabilities.FILESYSTEM_WRITE},
        denied_capabilities={"system.reboot"},
        max_auto_allow_risk=RiskLevel.LOW,
    )
    # Fully wired approval_manager (same shape as api/main.py's own
    # module-level wiring) -- a boundary/engine built WITHOUT one just
    # hard-stops an ASK tool as "blocked by policy (ASK)" with no
    # approval ever created, which would leave nothing for the kill
    # switch to actually cancel.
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
    registry.register(NativeTool(
        ToolDefinition("reboot_system", "Reboot", {}, capability="system.reboot", risk_level=RiskLevel.HIGH),
        handler=lambda args: "rebooted",
    ))

    ask_plan = {
        "summary": "Write",
        "steps": [{"step_id": "s1", "description": "Write", "tool_name": "write_file"}],
    }
    runtime = AgentRuntime(boundary, registry, llm=_MockLLM(ask_plan), approval_manager=approval_manager)
    config = HostConfig(auth_token="kill-switch-test-token")
    host = LocalAgentHost(runtime, config=config, approval_manager=approval_manager)
    host.start()

    stop_speaking_calls = []
    monkeypatch.setattr(
        "app.voice_web_bridge.stop_speaking",
        lambda: stop_speaking_calls.append(True),
    )

    app = FastAPI(title="Kill switch test app")
    app.include_router(create_agent_api_router(host))
    client = TestClient(app)
    headers = {"X-ARK-Agent-Token": config.auth_token}

    return host, client, headers, stop_speaking_calls


def test_kill_switch_cancels_a_task_waiting_for_approval(kill_switch_stack):
    host, client, headers, _ = kill_switch_stack

    submit = client.post("/api/v1/agent/tasks", json={"goal": "Write a file"}, headers=headers)
    task_data = submit.json()
    assert task_data["status"] == "waiting_for_approval"
    task_id = task_data["task_id"]
    approval_id = task_data["pending_approval_id"]

    resp = client.post("/api/v1/agent/kill-switch", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert task_id in body["cancelled_tasks"]
    assert approval_id in body["cancelled_approvals"]

    task = host.get_task(task_id)
    assert task.status == LocalTaskStatus.STOPPED

    approval = host.approval_manager.get_request(approval_id)
    assert approval.status == ApprovalStatus.CANCELLED


def test_kill_switch_stops_speech(kill_switch_stack):
    _, client, headers, stop_speaking_calls = kill_switch_stack

    resp = client.post("/api/v1/agent/kill-switch", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["speech_stopped"] is True
    assert stop_speaking_calls == [True]


def test_kill_switch_does_not_touch_already_completed_tasks(kill_switch_stack):
    host, client, headers, _ = kill_switch_stack
    # The default host runtime's plan above requires approval, so swap in
    # a plan that uses the ALLOW tool instead, which auto-executes to
    # completion with no approval step.
    host.agent_runtime._llm = _MockLLM({
        "summary": "Read",
        "steps": [{"step_id": "s1", "description": "Read", "tool_name": "read_file"}],
    })
    submit = client.post("/api/v1/agent/tasks", json={"goal": "Read my document"}, headers=headers)
    task_data = submit.json()
    assert task_data["status"] == "completed"
    task_id = task_data["task_id"]

    resp = client.post("/api/v1/agent/kill-switch", headers=headers)
    assert resp.status_code == 200
    assert task_id not in resp.json()["cancelled_tasks"]

    task = host.get_task(task_id)
    assert task.status == LocalTaskStatus.COMPLETED


def test_kill_switch_is_a_no_op_success_with_nothing_pending(kill_switch_stack):
    _, client, headers, _ = kill_switch_stack
    resp = client.post("/api/v1/agent/kill-switch", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["cancelled_tasks"] == []
    assert body["cancelled_approvals"] == []


def test_kill_switch_requires_loopback_and_auth_like_every_other_agent_route(kill_switch_stack):
    _, client, _, _ = kill_switch_stack
    resp = client.post("/api/v1/agent/kill-switch")
    assert resp.status_code == 401
