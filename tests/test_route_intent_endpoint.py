"""
Real HTTP-level test of POST /api/v1/agent/route-intent -- real FastAPI
routing, real ToolRegistry/AgentRuntime/LocalAgentHost wiring (same
construction as api/main.py), but a MOCKED app.model_gateway.get_llm so
this stays in the fast suite (no real LLM call, no --run-integration
needed) -- app.intent_router.decide_route() itself is already covered
directly, with real edge cases, in tests/test_intent_router.py; this
file only proves the new endpoint is wired to it correctly end to end.
"""

import json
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


def test_route_intent_burst_does_not_reduce_tasks_budget(monkeypatch):
    """
    /route-intent has its own rate-limit bucket (app.rate_limiter.
    route_intent_limiter), separate from task_submission_limiter -- a
    burst of routing calls must never eat into /tasks' real submission
    budget. Real regression this pins: before this fix, both endpoints
    shared task_submission_limiter (max 10/60s), so routing alone could
    exhaust the budget real task submissions needed.
    """
    from app.rate_limiter import RATE_LIMIT_MAX_REQUESTS, ROUTE_INTENT_RATE_LIMIT_MAX_REQUESTS
    import app.agent_runtime as agent_runtime_module

    monkeypatch.setattr(model_gateway, "get_llm", lambda *a, **k: _FakeLLM('{"route": "agent"}'))
    # Consolidation-pass fix: this test ALSO posts to /tasks below, which goes
    # through AgentRuntime._create_plan() -- and app/agent_runtime.py does
    # `from app.model_gateway import get_llm` (a direct name import), so
    # patching model_gateway.get_llm above never reaches it. Confirmed live
    # before this fix: a single /tasks call here took ~32s (a REAL,
    # unmocked Groq call producing a genuinely LLM-reasoned plan, not the
    # fake '{"route": "agent"}' response at all), and the loop below made
    # enough such calls to exceed pytest's 90s per-test timeout -- the real
    # cause of a hang this test's own docstring says should never happen
    # ("no real LLM call needed"). Patch the name actually used.
    monkeypatch.setattr(agent_runtime_module, "get_llm",
                        lambda *a, **k: _FakeLLM(json.dumps({"summary": "test", "steps": [
                            {"step_id": "1", "description": "launch", "tool_name": "launch_application",
                             "arguments": {"app_id": "notepad"}, "expected_outcome": "opened"},
                        ]})))
    client = _build_client()

    # Burn well more than task_submission_limiter's own ceiling, entirely
    # on /route-intent.
    burst_count = RATE_LIMIT_MAX_REQUESTS * 2
    for _ in range(burst_count):
        r = client.post("/api/v1/agent/route-intent", json={"message": "Open Notepad.", "has_attachment": False})
        assert r.status_code == 200, r.text
    assert burst_count > RATE_LIMIT_MAX_REQUESTS, "test setup: burst must exceed /tasks' own ceiling to be meaningful"
    assert burst_count < ROUTE_INTENT_RATE_LIMIT_MAX_REQUESTS, "test setup: burst must stay inside route-intent's own ceiling"

    # /tasks must still have its full, untouched budget -- exactly
    # RATE_LIMIT_MAX_REQUESTS calls should succeed (not 429) even though
    # route-intent was just hit twice that many times.
    for i in range(RATE_LIMIT_MAX_REQUESTS):
        r = client.post("/api/v1/agent/tasks", json={"goal": f"Use the launch_application tool, attempt {i}."})
        assert r.status_code != 429, f"task submission #{i + 1} was wrongly rate-limited by route-intent's burst: {r.text}"


def test_route_intent_bucket_itself_returns_429_when_exhausted(monkeypatch):
    """The route-intent bucket is still a real limiter -- it must 429 once its OWN ceiling is exceeded."""
    from app.rate_limiter import ROUTE_INTENT_RATE_LIMIT_MAX_REQUESTS

    monkeypatch.setattr(model_gateway, "get_llm", lambda *a, **k: _FakeLLM('{"route": "chat"}'))
    client = _build_client()

    statuses = []
    for _ in range(ROUTE_INTENT_RATE_LIMIT_MAX_REQUESTS + 5):
        r = client.post("/api/v1/agent/route-intent", json={"message": "hi", "has_attachment": False})
        statuses.append(r.status_code)

    assert statuses[:ROUTE_INTENT_RATE_LIMIT_MAX_REQUESTS] == [200] * ROUTE_INTENT_RATE_LIMIT_MAX_REQUESTS
    assert 429 in statuses[ROUTE_INTENT_RATE_LIMIT_MAX_REQUESTS:], (
        f"expected a real 429 once the route-intent bucket's own ceiling was exceeded, got: {statuses}"
    )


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
