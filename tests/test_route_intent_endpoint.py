"""
Real HTTP-level test of POST /api/v1/agent/route-intent -- real FastAPI
routing, real ToolRegistry/AgentRuntime/LocalAgentHost wiring (same
construction as api/main.py), but a MOCKED app.model_gateway.get_llm so
this stays in the fast suite (no real LLM call, no --run-integration
needed) -- app.intent_router.decide_route() itself is already covered
directly, with real edge cases, in tests/test_intent_router.py; this
file only proves the new endpoint is wired to it correctly end to end.
"""

import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from fastapi import FastAPI
from starlette.testclient import TestClient

import app.model_gateway as model_gateway
from app.tool_registry import ToolRegistry, build_launch_application_tool
from app.permission_engine import PermissionEngine, PermissionPolicy
from app.execution_boundary import ExecutionBoundary
from app.agent_runtime import AgentRuntime
from app.approval_manager import ApprovalManager
from app.local_agent import LocalAgentHost, HostConfig
from app.agent_communication import create_agent_api_router


class _FakeResponse:
    def __init__(self, content):
        self.content = content


class _FakeLLM:
    def __init__(self, content):
        self._content = content

    def invoke(self, messages):
        return _FakeResponse(self._content)


def _build_client():
    registry = ToolRegistry()
    registry.register(build_launch_application_tool())

    approval_manager = ApprovalManager()
    engine = PermissionEngine(PermissionPolicy.default(), approval_manager=approval_manager)
    boundary = ExecutionBoundary(registry, engine, approval_manager=approval_manager)
    runtime = AgentRuntime(boundary, registry, approval_manager=approval_manager)
    host = LocalAgentHost(runtime, config=HostConfig(), approval_manager=approval_manager)
    host.start()

    app = FastAPI()
    app.include_router(create_agent_api_router(host))
    return TestClient(app)


def test_route_intent_returns_agent_for_a_real_agent_style_response(monkeypatch):
    monkeypatch.setattr(model_gateway, "get_llm", lambda *a, **k: _FakeLLM('{"route": "agent"}'))
    client = _build_client()

    resp = client.post("/api/v1/agent/route-intent", json={"message": "Open Notepad.", "has_attachment": False})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"route": "agent"}


def test_route_intent_returns_chat_for_a_real_chat_style_response(monkeypatch):
    monkeypatch.setattr(model_gateway, "get_llm", lambda *a, **k: _FakeLLM('{"route": "chat"}'))
    client = _build_client()

    resp = client.post("/api/v1/agent/route-intent", json={"message": "What's the capital of France?", "has_attachment": False})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"route": "chat"}


def test_route_intent_with_attachment_returns_chat_without_needing_the_llm_mocked(monkeypatch):
    def _fail(*a, **k):
        raise AssertionError("get_llm must not be called when has_attachment=True")

    monkeypatch.setattr(model_gateway, "get_llm", _fail)
    client = _build_client()

    resp = client.post("/api/v1/agent/route-intent", json={"message": "Open Notepad.", "has_attachment": True})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"route": "chat"}


def test_route_intent_llm_failure_returns_chat_not_a_500(monkeypatch):
    def _raise(*a, **k):
        raise RuntimeError("simulated real Groq failure")

    monkeypatch.setattr(model_gateway, "get_llm", _raise)
    client = _build_client()

    resp = client.post("/api/v1/agent/route-intent", json={"message": "Open Notepad.", "has_attachment": False})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"route": "chat"}


def test_route_intent_prompt_uses_the_live_registry(monkeypatch):
    """The real HTTP request reaches the real, live tool registry -- not a hardcoded list."""
    captured = []

    class _CapturingLLM:
        def invoke(self, messages):
            captured.append(messages)
            return _FakeResponse('{"route": "agent"}')

    monkeypatch.setattr(model_gateway, "get_llm", lambda *a, **k: _CapturingLLM())
    client = _build_client()

    client.post("/api/v1/agent/route-intent", json={"message": "Open Notepad.", "has_attachment": False})

    assert captured, "expected the (mocked) LLM to have been invoked"
    sent_text = " ".join(m.content for m in captured[0])
    assert "launch_application" in sent_text
