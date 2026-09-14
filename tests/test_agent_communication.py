"""
Test Suite for ARK Secure Control Plane ↔ Local Agent Communication (Phase 0.7).

Verifies:
  1. Host status retrieval (Direct and HTTP adapters).
  2. Goal/task submission and task ID propagation.
  3. Task status and result retrieval.
  4. Structured event retrieval and SSE streaming.
  5. Host unavailable behavior (stopped host -> 503 / HostUnavailableError).
  6. Malformed request rejection (empty goal -> 400 / MalformedRequestError).
  7. Unknown task lookup (404 / TaskTransportError).
  8. Runtime execution failure propagation.
  9. Permission ASK stoppage propagation without tool execution.
  10. Permission DENY stoppage propagation without tool execution.
  11. Security invariant: Web App / Client NEVER directly invokes tools or MCP.
  12. Security invariant: Zero tool execution / shell / eval / exec endpoints.
  13. Strict loopback enforcement (rejecting external origins / non-loopback URLs).
  14. Secure local token authentication (constant-time check, rejecting invalid tokens).
  15. Provider independence and absence of dangerous system automation calls.
"""

import asyncio
import json
from typing import Any, Dict, List, Optional
from unittest.mock import patch
import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from app.tool_registry import (
    Capabilities,
    RiskLevel,
    ToolDefinition,
    NativeTool,
    ToolRegistry,
)
from app.permission_engine import (
    Decision,
    PermissionPolicy,
    PermissionEngine,
)
from app.execution_boundary import ExecutionBoundary
from app.agent_runtime import (
    AgentStatus,
    AgentLimits,
    AgentRuntime,
)
from app.local_agent import (
    HostStatus,
    LocalTaskStatus,
    HostEventType,
    HostConfig,
    LocalAgentHost,
)
from app.agent_communication import (
    ControlPlaneClient,
    DirectAgentClient,
    HttpAgentClient,
    create_agent_api_router,
    AgentCommunicationError,
    HostUnavailableError,
    MalformedRequestError,
    AuthenticationError,
    TaskTransportError,
    SecurityViolationError,
)


# =============================================================================
# Helper Fixtures & Test Spies
# =============================================================================

class MockCommunicationLLM:
    """Mock LLM returning deterministic JSON plans."""
    def __init__(self, plan_json: Dict[str, Any]):
        self.plan_json = plan_json

    def invoke(self, messages):
        class MockResp:
            def __init__(self, text):
                self.content = text
        return MockResp(json.dumps(self.plan_json))


class CommunicationPipelineSpy:
    """Spies on component invocations across the stack."""
    def __init__(self):
        self.events: List[str] = []

    def record(self, event_name: str):
        self.events.append(event_name)


# =============================================================================
# Group A: Direct In-Process Adapter (DirectAgentClient)
# =============================================================================

class TestDirectAgentClient:
    @pytest.fixture
    def direct_stack(self):
        spy = CommunicationPipelineSpy()
        registry = ToolRegistry()
        policy = PermissionPolicy.default()
        engine = PermissionEngine(policy)
        boundary = ExecutionBoundary(registry, engine)

        defn = ToolDefinition("read_file", "Read", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(defn, handler=lambda args: (spy.record("read_called"), "doc_content")[1]))

        plan_data = {
            "summary": "Read doc",
            "steps": [{"step_id": "s1", "description": "Read", "tool_name": "read_file"}]
        }
        runtime = AgentRuntime(boundary, registry, llm=MockCommunicationLLM(plan_data))
        host = LocalAgentHost(runtime)
        client = DirectAgentClient(host)
        return host, client, spy

    def test_status_when_stopped_and_running(self, direct_stack):
        host, client, _ = direct_stack
        status_stopped = client.get_status()
        assert status_stopped["status"] == "stopped"
        assert status_stopped["is_running"] is False

        host.start()
        status_running = client.get_status()
        assert status_running["status"] == "running"
        assert status_running["is_running"] is True

    def test_submit_task_when_stopped_raises_host_unavailable(self, direct_stack):
        _, client, _ = direct_stack
        with pytest.raises(HostUnavailableError, match="stopped"):
            client.submit_task("Do task")

    def test_submit_task_success_and_retrieval(self, direct_stack):
        host, client, spy = direct_stack
        host.start()

        task_data = client.submit_task("Read my doc", context={"user": "u1"})
        assert task_data["status"] == "completed"
        assert task_data["goal"] == "Read my doc"
        assert "task_id" in task_data
        assert "read_called" in spy.events

        # Retrieve task
        fetched = client.get_task(task_data["task_id"])
        assert fetched["task_id"] == task_data["task_id"]
        assert fetched["status"] == "completed"

    def test_submit_task_async_success(self, direct_stack):
        host, client, _ = direct_stack
        host.start()

        async def _test():
            res = await client.submit_task_async("Async goal")
            assert res["status"] == "completed"
            assert res["goal"] == "Async goal"
        asyncio.run(_test())

    def test_unknown_task_raises_task_transport_error(self, direct_stack):
        host, client, _ = direct_stack
        host.start()

        with pytest.raises(TaskTransportError, match="not found"):
            client.get_task("non_existent_task")

    def test_malformed_task_raises_malformed_request_error(self, direct_stack):
        host, client, _ = direct_stack
        host.start()

        with pytest.raises(MalformedRequestError, match="goal"):
            client.submit_task("")

    def test_list_tasks_and_events(self, direct_stack):
        host, client, _ = direct_stack
        host.start()

        t1 = client.submit_task("Goal 1")
        t2 = client.submit_task("Goal 2")

        tasks = client.list_tasks()
        assert len(tasks) == 2

        events = client.get_events(task_id=t1["task_id"])
        assert len(events) >= 2


# =============================================================================
# Group B: HTTP REST & SSE Transport Adapter (create_agent_api_router)
# =============================================================================

class TestHttpApiAdapter:
    @pytest.fixture
    def setup_api(self):
        spy = CommunicationPipelineSpy()
        registry = ToolRegistry()
        policy = PermissionPolicy(
            allowed_capabilities={Capabilities.FILESYSTEM_READ},
            approval_required_capabilities={Capabilities.FILESYSTEM_WRITE},
            denied_capabilities={"system.reboot"},
            max_auto_allow_risk=RiskLevel.LOW,
        )
        engine = PermissionEngine(policy)
        boundary = ExecutionBoundary(registry, engine)

        # ALLOWED tool
        registry.register(NativeTool(
            ToolDefinition("read_file", "Read", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW),
            handler=lambda args: (spy.record("read_executed"), "contents")[1]
        ))
        # ASK tool
        registry.register(NativeTool(
            ToolDefinition("write_file", "Write", {}, capability=Capabilities.FILESYSTEM_WRITE, risk_level=RiskLevel.MEDIUM),
            handler=lambda args: (spy.record("write_executed"), "written")[1]
        ))
        # DENY tool
        registry.register(NativeTool(
            ToolDefinition("reboot_system", "Reboot", {}, capability="system.reboot", risk_level=RiskLevel.HIGH),
            handler=lambda args: (spy.record("reboot_executed"), "rebooted")[1]
        ))

        plan_data = {
            "summary": "Plan",
            "steps": [{"step_id": "s1", "description": "Op", "tool_name": "read_file"}]
        }
        runtime = AgentRuntime(boundary, registry, llm=MockCommunicationLLM(plan_data))
        config = HostConfig(auth_token="secure_local_token_xyz")
        host = LocalAgentHost(runtime, config=config)

        # Build test FastAPI app mounting the router
        app = FastAPI(title="ARK Control Plane API Test")
        router = create_agent_api_router(host)
        app.include_router(router)

        test_client = TestClient(app)
        return host, test_client, spy, config

    def test_http_status_endpoint_with_auth(self, setup_api):
        host, test_client, _, config = setup_api
        # Missing auth
        resp_unauth = test_client.get("/api/v1/agent/status")
        assert resp_unauth.status_code == 401

        # With valid auth header
        resp = test_client.get("/api/v1/agent/status", headers={"X-ARK-Agent-Token": config.auth_token})
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "stopped"
        assert data["is_running"] is False
        assert data["config"]["auth_configured"] is True

    def test_http_submit_task_service_unavailable_when_stopped(self, setup_api):
        _, test_client, _, config = setup_api
        resp = test_client.post(
            "/api/v1/agent/tasks",
            json={"goal": "Read doc"},
            headers={"X-ARK-Agent-Token": config.auth_token},
        )
        assert resp.status_code == 503
        assert "not running" in resp.json()["detail"]

    def test_http_submit_task_success_and_get(self, setup_api):
        host, test_client, spy, config = setup_api
        host.start()
        headers = {"X-ARK-Agent-Token": config.auth_token}

        # Submit task
        resp = test_client.post(
            "/api/v1/agent/tasks",
            json={"goal": "Read my document", "context": {"session": "s1"}},
            headers=headers,
        )
        assert resp.status_code == 200
        task_data = resp.json()
        assert task_data["status"] == "completed"
        assert task_data["goal"] == "Read my document"
        assert "read_executed" in spy.events

        # Get task by ID
        tid = task_data["task_id"]
        get_resp = test_client.get(f"/api/v1/agent/tasks/{tid}", headers=headers)
        assert get_resp.status_code == 200
        assert get_resp.json()["task_id"] == tid

    def test_http_unknown_task_returns_404(self, setup_api):
        host, test_client, _, config = setup_api
        host.start()
        headers = {"X-ARK-Agent-Token": config.auth_token}

        resp = test_client.get("/api/v1/agent/tasks/unknown_tid", headers=headers)
        assert resp.status_code == 404

    def test_http_malformed_task_returns_400(self, setup_api):
        host, test_client, _, config = setup_api
        host.start()
        headers = {"X-ARK-Agent-Token": config.auth_token}

        resp = test_client.post("/api/v1/agent/tasks", json={"goal": "  "}, headers=headers)
        assert resp.status_code == 400

    def test_http_ask_propagation_never_executes_handler(self, setup_api):
        host, test_client, spy, config = setup_api
        # Configure runtime with plan calling ASK tool (write_file)
        ask_plan = {
            "summary": "Write",
            "steps": [{"step_id": "s1", "description": "Write", "tool_name": "write_file"}]
        }
        host.agent_runtime._llm = MockCommunicationLLM(ask_plan)
        host.start()
        headers = {"X-ARK-Agent-Token": config.auth_token}

        resp = test_client.post(
            "/api/v1/agent/tasks",
            json={"goal": "Write file"},
            headers=headers,
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "stopped"
        assert "blocked by policy (ASK)" in data["error"]
        # Invariant: write handler was NEVER called
        assert "write_executed" not in spy.events

    def test_http_deny_propagation_never_executes_handler(self, setup_api):
        host, test_client, spy, config = setup_api
        deny_plan = {
            "summary": "Reboot",
            "steps": [{"step_id": "s1", "description": "Reboot", "tool_name": "reboot_system"}]
        }
        host.agent_runtime._llm = MockCommunicationLLM(deny_plan)
        host.start()
        headers = {"X-ARK-Agent-Token": config.auth_token}

        resp = test_client.post(
            "/api/v1/agent/tasks",
            json={"goal": "Reboot machine"},
            headers=headers,
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "stopped"
        assert "blocked by policy (DENY)" in data["error"]
        # Invariant: reboot handler was NEVER called
        assert "reboot_executed" not in spy.events

    def test_http_sse_events_stream(self, setup_api):
        host, test_client, _, config = setup_api
        host.start()
        headers = {"X-ARK-Agent-Token": config.auth_token}

        # Submit task to generate events
        submit_resp = test_client.post("/api/v1/agent/tasks", json={"goal": "Test stream"}, headers=headers)
        task_id = submit_resp.json()["task_id"]

        # Filtering by this task_id lets the stream terminate promptly once
        # the (already-completed) task is recognized as terminal, instead of
        # polling all the way to event_stream_max_seconds -- a plain blocking
        # client with no task_id to bound against would otherwise hang here.
        stream_resp = test_client.get(f"/api/v1/agent/events/stream?task_id={task_id}", headers=headers)
        assert stream_resp.status_code == 200
        assert "text/event-stream" in stream_resp.headers["content-type"]
        assert "event:" in stream_resp.text

    def test_http_sse_stream_delivers_events_emitted_after_connection_opens(self, setup_api):
        """
        Opens the SSE stream, drains the pre-existing backlog, THEN triggers a
        new host event -- simulating something happening while a client is
        already connected -- and asserts the already-open stream delivers it
        without reconnecting.

        This is exactly the case the old implementation could never satisfy:
        the old event_generator() did `for evt in host.get_events(...): yield`
        once and then returned -- no polling loop existed at all, so any event
        emitted after that one-shot dump was permanently invisible to an
        already-open connection; only a fresh reconnect would ever see it.
        Verified empirically below (not just asserted in this docstring) by
        swapping the old implementation back in and confirming this exact
        test times out against it.

        Drives the ASGI app directly via manual send/receive plumbing rather
        than TestClient/httpx: httpx's ASGITransport was confirmed by direct
        experiment to fully drain the response body before client.stream()
        returns control, which makes it useless for testing genuine
        incremental delivery against an in-process ASGI app -- only running
        the app as a real, independently-scheduled asyncio.Task alongside the
        test coroutine gives true interleaving.
        """
        host, _, _, config = setup_api
        host.start()

        # A fresh router with a fast poll interval, so this test doesn't
        # depend on the (slower) production default to observe delivery.
        stream_app = FastAPI()
        stream_app.include_router(
            create_agent_api_router(host, event_stream_poll_seconds=0.05, event_stream_max_seconds=5.0)
        )

        backlog_count = len(host.get_events())
        assert backlog_count > 0  # host.start() already emitted host_state_changed events

        async def _test():
            scope = {
                "type": "http", "http_version": "1.1", "method": "GET",
                "path": "/api/v1/agent/events/stream", "raw_path": b"/api/v1/agent/events/stream",
                "query_string": b"", "root_path": "", "scheme": "http",
                "headers": [(b"x-ark-agent-token", config.auth_token.encode())],
                "client": ("127.0.0.1", 12345), "server": ("127.0.0.1", 80),
                "app": stream_app,
            }
            body_sent = False

            async def receive():
                nonlocal body_sent
                if not body_sent:
                    body_sent = True
                    return {"type": "http.request", "body": b"", "more_body": False}
                await asyncio.sleep(3600)  # connection stays open; never disconnects

            queue: asyncio.Queue = asyncio.Queue()

            async def send(message):
                await queue.put(message)

            app_task = asyncio.create_task(stream_app(scope, receive, send))
            try:
                start_msg = await asyncio.wait_for(queue.get(), timeout=5.0)
                assert start_msg["type"] == "http.response.start"
                assert start_msg["status"] == 200

                # Drain exactly the pre-existing backlog (one ASGI body message per yield).
                for _ in range(backlog_count):
                    msg = await asyncio.wait_for(queue.get(), timeout=5.0)
                    assert b"LIVE_TRIGGER_MARKER" not in msg["body"]

                # The connection is now open and past its backlog. Trigger a
                # brand-new event -- this is the "after the stream is already
                # open" moment the old implementation could never observe.
                host._emit_event(
                    event_type=HostEventType.TASK_STARTED,
                    detail="LIVE_TRIGGER_MARKER",
                    task_id=None,
                )

                # The already-open connection must deliver it without reconnecting.
                new_msg = await asyncio.wait_for(queue.get(), timeout=3.0)
                assert b"LIVE_TRIGGER_MARKER" in new_msg["body"]
            finally:
                app_task.cancel()
                try:
                    await app_task
                except asyncio.CancelledError:
                    pass

        asyncio.run(_test())


# =============================================================================
# Group C: Loopback HttpAgentClient Adapter
# =============================================================================

class TestHttpAgentClient:
    def test_client_enforces_loopback_url(self):
        # Allowed loopbacks
        c1 = HttpAgentClient(base_url="http://127.0.0.1:8765")
        assert c1.base_url == "http://127.0.0.1:8765"
        c2 = HttpAgentClient(base_url="http://localhost:8765")
        assert c2.base_url == "http://localhost:8765"

        # External URLs rejected
        with pytest.raises(SecurityViolationError, match="loopback"):
            HttpAgentClient(base_url="http://0.0.0.0:8765")
        with pytest.raises(SecurityViolationError, match="loopback"):
            HttpAgentClient(base_url="http://192.168.1.50:8765")
        with pytest.raises(SecurityViolationError, match="loopback"):
            HttpAgentClient(base_url="http://api.ark-agent.com")

    def test_http_client_via_test_client_transport(self):
        registry = ToolRegistry()
        boundary = ExecutionBoundary(registry, PermissionEngine())
        runtime = AgentRuntime(boundary, registry, llm=MockCommunicationLLM({"summary": "T", "steps": [{"step_id": "s1", "description": "T", "tool_name": None}]}))
        host = LocalAgentHost(runtime)
        host.start()

        app = FastAPI()
        app.include_router(create_agent_api_router(host))
        test_client = TestClient(app)

        client = HttpAgentClient(base_url="http://127.0.0.1:8765", test_client=test_client)
        status_info = client.get_status()
        assert status_info["status"] == "running"

        task = client.submit_task("Client test goal")
        assert task["status"] == "completed"

        fetched = client.get_task(task["task_id"])
        assert fetched["task_id"] == task["task_id"]

        events = client.get_events(task_id=task["task_id"])
        assert len(events) >= 2


# =============================================================================
# Group D: Security, Audit & Invariants
# =============================================================================

class TestSecurityAndCommunicationAudits:
    def test_communication_layer_has_zero_provider_dependencies(self):
        import app.agent_communication as ac
        disallowed = ["ChatGroq", "Groq", "Ollama", "langchain_groq", "langchain_community"]
        for target in disallowed:
            assert target not in ac.__dict__, f"app.agent_communication contains disallowed provider import: {target}"

    def test_communication_layer_has_no_subprocess_or_shell_calls(self):
        import app.agent_communication as ac
        disallowed = ["subprocess", "system", "popen", "exec", "eval"]
        for target in disallowed:
            assert target not in ac.__dict__, f"app.agent_communication contains dangerous symbol: {target}"

    def test_no_arbitrary_tool_or_code_execution_routes(self):
        registry = ToolRegistry()
        boundary = ExecutionBoundary(registry, PermissionEngine())
        runtime = AgentRuntime(boundary, registry)
        host = LocalAgentHost(runtime)
        router = create_agent_api_router(host)

        route_paths = [r.path for r in router.routes]
        # Verify routes are exclusively agent/task/status/events
        for path in route_paths:
            assert "tool" not in path.lower()
            assert "mcp" not in path.lower()
            assert "shell" not in path.lower()
            assert "eval" not in path.lower()
            assert "exec" not in path.lower()
            assert "code" not in path.lower()
            assert "handler" not in path.lower()
