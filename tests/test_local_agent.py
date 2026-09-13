"""
Test Suite for ARK Local Agent Host (Phase 0.6).

Verifies:
  1. Host initial state (STOPPED).
  2. Synchronous & asynchronous startup and shutdown.
  3. Valid lifecycle transitions and rejection of invalid transitions.
  4. Task submission while stopped (HostNotRunningError).
  5. Task submission while running (success, failure, stopped).
  6. Task ID generation, lookup, and unknown task lookup (TaskNotFoundError).
  7. Task and Result JSON serialization.
  8. Full integration with AgentRuntime, ExecutionBoundary, and PermissionEngine.
  9. Security invariant: Host NEVER directly invokes tools, handlers, MCP, or shell.
  10. Security invariant: Permission blocks (ASK/DENY) propagate correctly without bypass.
  11. Event generation, ordering, serialization, and bounded history.
  12. Event listener subscription and dispatch.
  13. Malformed task input rejection.
  14. Strict loopback network configuration enforcement (rejecting 0.0.0.0).
  15. Provider independence and absence of dangerous system automation calls.
"""

import asyncio
import json
import time
from typing import Any, Dict, List, Optional
import pytest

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
    AgentStep,
    AgentPlan,
    AgentObservation,
    AgentVerification,
    AgentTraceEvent,
    AgentResult,
    AgentRuntime,
)
from app.local_agent import (
    HostStatus,
    LocalTaskStatus,
    HostEventType,
    HostConfig,
    HostEvent,
    LocalAgentTask,
    LocalAgentHost,
    LocalAgentError,
    HostLifecycleError,
    HostNotRunningError,
    InvalidTaskError,
    TaskNotFoundError,
    HostStartupError,
    HostShutdownError,
    HostConfigError,
)


# =============================================================================
# Helper Fixtures & Test Spies
# =============================================================================

class MockPlanLLM:
    """Deterministic LLM for Mocking AgentRuntime planning."""
    def __init__(self, plan_json: Dict[str, Any]):
        self.plan_json = plan_json

    def invoke(self, messages):
        class MockResp:
            def __init__(self, text):
                self.content = text
        return MockResp(json.dumps(self.plan_json))


class HostPipelineSpy:
    """Spies on component invocations across the entire stack."""
    def __init__(self):
        self.events: List[str] = []

    def record(self, event_name: str):
        self.events.append(event_name)


# =============================================================================
# Group A: Host Configuration & Security Boundaries
# =============================================================================

class TestHostConfigAndSecurity:
    def test_default_config_binds_to_loopback(self):
        config = HostConfig()
        assert config.host == "127.0.0.1"
        assert config.port == 8765
        assert config.max_stored_tasks == 100
        assert config.max_stored_events == 1000

    def test_localhost_and_ipv6_loopback_allowed(self):
        c1 = HostConfig(host="localhost")
        assert c1.host == "localhost"
        c2 = HostConfig(host="::1")
        assert c2.host == "::1"

    def test_external_ip_and_all_interfaces_prohibited(self):
        with pytest.raises(HostConfigError, match="loopback"):
            HostConfig(host="0.0.0.0")
        with pytest.raises(HostConfigError, match="loopback"):
            HostConfig(host="192.168.1.100")
        with pytest.raises(HostConfigError, match="loopback"):
            HostConfig(host="example.com")

    def test_invalid_ports_and_limits_rejected(self):
        with pytest.raises(HostConfigError, match="port"):
            HostConfig(port=80)  # Privileged port
        with pytest.raises(HostConfigError, match="port"):
            HostConfig(port=70000)  # Out of range
        with pytest.raises(HostConfigError, match="max_stored_tasks"):
            HostConfig(max_stored_tasks=0)
        with pytest.raises(HostConfigError, match="max_stored_events"):
            HostConfig(max_stored_events=-5)

    def test_config_to_dict_serialization(self):
        config = HostConfig(auth_token="secret-token-123")
        d = config.to_dict()
        assert d["host"] == "127.0.0.1"
        assert d["auth_configured"] is True
        # Must not expose the raw secret in config dump
        assert "secret-token-123" not in str(d)
        json.dumps(d)


# =============================================================================
# Group B: Host Lifecycle & State Machine
# =============================================================================

class TestHostLifecycle:
    @pytest.fixture
    def basic_host(self):
        registry = ToolRegistry()
        boundary = ExecutionBoundary(registry, PermissionEngine())
        runtime = AgentRuntime(boundary, registry)
        return LocalAgentHost(runtime)

    def test_initial_state_is_stopped(self, basic_host):
        assert basic_host.status == HostStatus.STOPPED
        assert basic_host.is_running is False

    def test_start_and_stop_lifecycle(self, basic_host):
        basic_host.start()
        assert basic_host.status == HostStatus.RUNNING
        assert basic_host.is_running is True

        basic_host.stop()
        assert basic_host.status == HostStatus.STOPPED
        assert basic_host.is_running is False

    def test_start_is_idempotent(self, basic_host):
        basic_host.start()
        basic_host.start()  # Calling start again while running should not error
        assert basic_host.status == HostStatus.RUNNING

    def test_stop_is_idempotent(self, basic_host):
        basic_host.stop()
        basic_host.stop()  # Calling stop again while stopped should not error
        assert basic_host.status == HostStatus.STOPPED

    def test_async_start_and_stop(self, basic_host):
        async def _test():
            await basic_host.start_async()
            assert basic_host.status == HostStatus.RUNNING
            await basic_host.stop_async()
            assert basic_host.status == HostStatus.STOPPED
        asyncio.run(_test())

    def test_invalid_lifecycle_transition_raises(self, basic_host):
        # Direct STOPPED -> STOPPED via transition or illegal transitions
        with pytest.raises(HostLifecycleError, match="Illegal host lifecycle transition"):
            basic_host._transition(HostStatus.RUNNING)  # Must go through STARTING first

    def test_state_change_emits_event(self, basic_host):
        events = []
        basic_host.add_event_listener(lambda e: events.append(e))
        basic_host.start()
        basic_host.stop()

        state_events = [e for e in events if e.event_type == HostEventType.HOST_STATE_CHANGED.value]
        assert len(state_events) >= 4  # STOPPED->STARTING, STARTING->RUNNING, RUNNING->STOPPING, STOPPING->STOPPED


# =============================================================================
# Group C: Task Submission, Lookup & Limits
# =============================================================================

class TestTaskManagement:
    @pytest.fixture
    def setup_stack(self):
        spy = HostPipelineSpy()
        registry = ToolRegistry()
        policy = PermissionPolicy.default()
        engine = PermissionEngine(policy)
        boundary = ExecutionBoundary(registry, engine)

        defn = ToolDefinition(
            name="echo_tool",
            description="Echoes input",
            input_schema={"properties": {"msg": {"type": "string"}}},
            capability=Capabilities.FILESYSTEM_READ,
            risk_level=RiskLevel.LOW,
        )
        registry.register(NativeTool(
            defn,
            handler=lambda args: (spy.record("handler_called"), f"echo: {args.get('msg')}")[1]
        ))

        plan_data = {
            "summary": "Echo plan",
            "steps": [
                {"step_id": "s1", "description": "Echo", "tool_name": "echo_tool", "arguments": {"msg": "hello"}}
            ]
        }
        runtime = AgentRuntime(boundary, registry, llm=MockPlanLLM(plan_data))
        host = LocalAgentHost(runtime)
        return host, spy

    def test_submit_task_while_stopped_raises(self, setup_stack):
        host, spy = setup_stack
        with pytest.raises(HostNotRunningError, match="stopped"):
            host.submit_task("Run goal")

    def test_submit_task_success(self, setup_stack):
        host, spy = setup_stack
        host.start()

        task = host.submit_task("Test goal", context={"env": "test"})
        assert task.status == LocalTaskStatus.COMPLETED
        assert task.goal == "Test goal"
        assert task.task_id.startswith("task_")
        assert task.created_at is not None
        assert task.started_at is not None
        assert task.completed_at is not None
        assert task.result is not None
        assert "handler_called" in spy.events

    def test_submit_task_async_success(self, setup_stack):
        host, spy = setup_stack

        async def _test():
            await host.start_async()
            task = await host.submit_task_async("Async test goal")
            assert task.status == LocalTaskStatus.COMPLETED
            assert task.goal == "Async test goal"
            assert task.result.is_success is True
            await host.stop_async()

        asyncio.run(_test())

    def test_task_lookup_and_unknown_task_error(self, setup_stack):
        host, _ = setup_stack
        host.start()

        task = host.submit_task("Lookup goal")
        fetched = host.get_task(task.task_id)
        assert fetched.task_id == task.task_id
        assert fetched.goal == "Lookup goal"

        with pytest.raises(TaskNotFoundError, match="ghost_task_id"):
            host.get_task("ghost_task_id")

    def test_list_tasks(self, setup_stack):
        host, _ = setup_stack
        host.start()

        host.submit_task("Goal 1")
        host.submit_task("Goal 2")
        host.submit_task("Goal 3")

        all_tasks = host.list_tasks()
        assert len(all_tasks) == 3

        limited = host.list_tasks(limit=2)
        assert len(limited) == 2
        assert limited[-1].goal == "Goal 3"

    def test_malformed_task_input_rejected(self, setup_stack):
        host, _ = setup_stack
        host.start()

        with pytest.raises(InvalidTaskError, match="goal"):
            host.submit_task("")
        with pytest.raises(InvalidTaskError, match="goal"):
            host.submit_task("   ")
        with pytest.raises(InvalidTaskError, match="goal"):
            host.submit_task(None)

    def test_task_and_result_json_serialization(self, setup_stack):
        host, _ = setup_stack
        host.start()

        task = host.submit_task("Serialization goal")
        d = task.to_dict()
        assert d["status"] == "completed"
        assert d["goal"] == "Serialization goal"
        assert d["result"] is not None
        assert "plan" in d["result"]
        # Ensure complete JSON serializability
        json_str = json.dumps(d)
        assert "completed" in json_str

    def test_bounded_task_storage_eviction(self):
        registry = ToolRegistry()
        boundary = ExecutionBoundary(registry, PermissionEngine())
        plan_data = {
            "summary": "Reasoning",
            "steps": [{"step_id": "s1", "description": "Think", "tool_name": None}]
        }
        runtime = AgentRuntime(boundary, registry, llm=MockPlanLLM(plan_data))
        # Host config with max_stored_tasks = 3
        config = HostConfig(max_stored_tasks=3)
        host = LocalAgentHost(runtime, config=config)
        host.start()

        for i in range(5):
            host.submit_task(f"Task {i}")

        stored = host.list_tasks()
        assert len(stored) == 3
        assert stored[-1].goal == "Task 4"


# =============================================================================
# Group D: Execution Boundaries & Permission Invariants
# =============================================================================

class TestExecutionInvariantsAndPermissions:
    @pytest.fixture
    def setup_permission_host(self):
        spy = HostPipelineSpy()
        registry = ToolRegistry()
        policy = PermissionPolicy(
            allowed_capabilities={Capabilities.FILESYSTEM_READ},
            approval_required_capabilities={Capabilities.FILESYSTEM_WRITE},
            denied_capabilities={"system.power"},
            max_auto_allow_risk=RiskLevel.LOW,
        )
        engine = PermissionEngine(policy)
        boundary = ExecutionBoundary(registry, engine)

        # 1. ALLOWED tool
        d_read = ToolDefinition("read_file", "Read", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(d_read, handler=lambda args: (spy.record("read_called"), "file_data")[1]))

        # 2. ASK tool
        d_write = ToolDefinition("write_file", "Write", {}, capability=Capabilities.FILESYSTEM_WRITE, risk_level=RiskLevel.MEDIUM)
        registry.register(NativeTool(d_write, handler=lambda args: (spy.record("write_called"), "written")[1]))

        # 3. DENY tool
        d_deny = ToolDefinition("power_off", "Off", {}, capability="system.power", risk_level=RiskLevel.HIGH)
        registry.register(NativeTool(d_deny, handler=lambda args: (spy.record("power_called"), "off")[1]))

        return registry, boundary, spy

    def test_permission_ask_stops_safely_without_calling_handler(self, setup_permission_host):
        registry, boundary, spy = setup_permission_host
        plan_data = {
            "summary": "Write doc",
            "steps": [{"step_id": "s1", "description": "Write", "tool_name": "write_file"}]
        }
        runtime = AgentRuntime(boundary, registry, llm=MockPlanLLM(plan_data))
        host = LocalAgentHost(runtime)
        host.start()

        task = host.submit_task("Write file")
        assert task.status == LocalTaskStatus.STOPPED
        assert "blocked by policy (ASK)" in task.error
        # Invariant: write_called handler was NEVER invoked
        assert "write_called" not in spy.events

    def test_permission_deny_stops_safely_without_calling_handler(self, setup_permission_host):
        registry, boundary, spy = setup_permission_host
        plan_data = {
            "summary": "Power off",
            "steps": [{"step_id": "s1", "description": "Off", "tool_name": "power_off"}]
        }
        runtime = AgentRuntime(boundary, registry, llm=MockPlanLLM(plan_data))
        host = LocalAgentHost(runtime)
        host.start()

        task = host.submit_task("Turn off system")
        assert task.status == LocalTaskStatus.STOPPED
        assert "blocked by policy (DENY)" in task.error
        # Invariant: power_called handler was NEVER invoked
        assert "power_called" not in spy.events

    def test_runtime_failure_propagation(self):
        registry = ToolRegistry()
        defn = ToolDefinition("failing_tool", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(defn, handler=lambda args: 1 / 0))
        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()))

        plan_data = {
            "summary": "Fail",
            "steps": [{"step_id": "s1", "description": "Fail", "tool_name": "failing_tool"}]
        }
        # max_replans=0
        limits = AgentLimits(max_replans=0)
        runtime = AgentRuntime(boundary, registry, limits=limits, llm=MockPlanLLM(plan_data))
        host = LocalAgentHost(runtime)
        host.start()

        task = host.submit_task("Execute failing tool")
        assert task.status == LocalTaskStatus.FAILED
        assert task.error is not None


# =============================================================================
# Group E: Structured Events & Streaming Listeners
# =============================================================================

class TestHostEventsAndListeners:
    def test_event_lifecycle_and_ordering(self):
        registry = ToolRegistry()
        boundary = ExecutionBoundary(registry, PermissionEngine())
        plan_data = {
            "summary": "Reasoning only",
            "steps": [{"step_id": "s1", "description": "Think", "tool_name": None}]
        }
        runtime = AgentRuntime(boundary, registry, llm=MockPlanLLM(plan_data))
        host = LocalAgentHost(runtime)
        host.start()

        task = host.submit_task("Goal for event test")
        events = host.get_events(task_id=task.task_id)

        event_types = [e.event_type for e in events]
        assert HostEventType.TASK_SUBMITTED.value in event_types
        assert HostEventType.TASK_STARTED.value in event_types
        assert HostEventType.TASK_COMPLETED.value in event_types

        # Timestamp ordering check
        timestamps = [e.timestamp for e in events]
        assert timestamps == sorted(timestamps)

    def test_event_listener_callback(self):
        registry = ToolRegistry()
        boundary = ExecutionBoundary(registry, PermissionEngine())
        plan_data = {
            "summary": "Reasoning",
            "steps": [{"step_id": "s1", "description": "Think", "tool_name": None}]
        }
        runtime = AgentRuntime(boundary, registry, llm=MockPlanLLM(plan_data))
        host = LocalAgentHost(runtime)

        received_events = []
        listener = lambda evt: received_events.append(evt)
        host.add_event_listener(listener)

        host.start()
        host.submit_task("Listen goal")
        host.stop()

        assert len(received_events) >= 5
        # Unsubscribe listener
        host.remove_event_listener(listener)
        count_before = len(received_events)
        host.start()
        assert len(received_events) == count_before

    def test_bounded_event_history(self):
        registry = ToolRegistry()
        boundary = ExecutionBoundary(registry, PermissionEngine())
        runtime = AgentRuntime(boundary, registry)
        # Bounded event limit = 5
        config = HostConfig(max_stored_events=5)
        host = LocalAgentHost(runtime, config=config)

        for i in range(10):
            host._emit_event(HostEventType.HOST_STATE_CHANGED, f"Event {i}")

        events = host.get_events()
        assert len(events) == 5
        assert events[-1].detail == "Event 9"

    def test_event_serialization(self):
        evt = HostEvent(
            event_type=HostEventType.TASK_STARTED,
            detail="Task began",
            task_id="task_123",
            data={"key": "val"},
        )
        d = evt.to_dict()
        assert d["event_type"] == "task_started"
        assert d["task_id"] == "task_123"
        assert d["data"] == {"key": "val"}
        json.dumps(d)


# =============================================================================
# Group F: Security & Provider Independence Audits
# =============================================================================

class TestSecurityAndIndependenceAudits:
    def test_local_agent_has_zero_provider_dependencies(self):
        import app.local_agent as la
        disallowed = ["ChatGroq", "Groq", "Ollama", "langchain_groq", "langchain_community"]
        for target in disallowed:
            assert target not in la.__dict__, f"app.local_agent contains disallowed provider import: {target}"

    def test_local_agent_has_no_subprocess_or_shell_calls(self):
        import app.local_agent as la
        disallowed = ["subprocess", "system", "popen", "exec", "eval"]
        for target in disallowed:
            assert target not in la.__dict__, f"app.local_agent contains dangerous symbol: {target}"

    def test_shutdown_rejects_new_tasks(self):
        registry = ToolRegistry()
        boundary = ExecutionBoundary(registry, PermissionEngine())
        runtime = AgentRuntime(boundary, registry)
        host = LocalAgentHost(runtime)

        host.start()
        host.stop()

        assert host.is_running is False
        with pytest.raises(HostNotRunningError, match="stopped"):
            host.submit_task("Task during shutdown")
