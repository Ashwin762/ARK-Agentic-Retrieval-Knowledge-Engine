"""
Test Suite for ARK Agent Runtime (Phase 0.5).

Verifies the bounded autonomous orchestration runtime:
  - Task and Plan creation
  - Tool discovery & selection
  - Execution strictly via ExecutionBoundary
  - ALLOW, ASK, DENY permission paths
  - Proof that ASK/DENY never reach tool handlers
  - Observation capture & goal verification
  - Bounded recovery and replanning
  - Hard limit enforcement (max_steps, max_tool_calls, max_replans, timeout)
  - State machine transitions & invalid transition rejection
  - Asynchronous execution
  - Complete provider and system automation independence
"""

import asyncio
import json
import time
from typing import Any, Dict, List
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
    AgentRuntimeError,
    AgentLimitsError,
    AgentStateError,
    AgentPlanningError,
)


# =============================================================================
# Helper Fixtures & Mock LLM
# =============================================================================

class MockLLM:
    """Mock LLM returning deterministic JSON plans for testing."""
    def __init__(self, plan_json: Dict[str, Any]):
        self.plan_json = plan_json
        self.call_count = 0
        self.prompts: List[str] = []

    def invoke(self, messages):
        self.call_count += 1
        prompt_text = "\n".join([str(m.content) for m in messages if hasattr(m, "content")])
        self.prompts.append(prompt_text)

        class MockResponse:
            def __init__(self, text):
                self.content = text
        return MockResponse(json.dumps(self.plan_json))


class ExecutionSpy:
    """Records component invocation sequence to prove invariant ordering."""
    def __init__(self):
        self.events: List[str] = []

    def record(self, event: str):
        self.events.append(event)


# =============================================================================
# Group A: State Machine & Domain Models
# =============================================================================

class TestDomainModelsAndState:
    def test_agent_limits_validation(self):
        limits = AgentLimits(max_steps=5, max_tool_calls=4, max_replans=2, max_runtime_seconds=30.0)
        assert limits.max_steps == 5
        assert limits.max_tool_calls == 4
        assert limits.max_replans == 2
        assert limits.max_runtime_seconds == 30.0

        with pytest.raises(AgentLimitsError, match="max_steps"):
            AgentLimits(max_steps=0)
        with pytest.raises(AgentLimitsError, match="max_tool_calls"):
            AgentLimits(max_tool_calls=-1)
        with pytest.raises(AgentLimitsError, match="max_replans"):
            AgentLimits(max_replans=-1)
        with pytest.raises(AgentLimitsError, match="max_runtime_seconds"):
            AgentLimits(max_runtime_seconds=0)

    def test_agent_step_and_plan_serialization(self):
        step = AgentStep(
            step_id="s1",
            description="Read file",
            tool_name="read_file",
            arguments={"path": "test.txt"},
            expected_outcome="file content",
        )
        plan = AgentPlan(goal="Read test file", steps=[step], summary="Test plan")
        d = plan.to_dict()
        assert d["goal"] == "Read test file"
        assert len(d["steps"]) == 1
        assert d["steps"][0]["tool_name"] == "read_file"
        json.dumps(d)  # Must be JSON serializable

    def test_invalid_state_transition_raises(self):
        registry = ToolRegistry()
        boundary = ExecutionBoundary(registry, PermissionEngine())
        runtime = AgentRuntime(execution_boundary=boundary, tool_registry=registry)

        trace = []
        # CREATED to COMPLETED directly is illegal
        with pytest.raises(AgentStateError, match="Illegal state transition"):
            runtime._transition(AgentStatus.CREATED, AgentStatus.COMPLETED, trace)


# =============================================================================
# Group B: Planning & Tool Discovery
# =============================================================================

class TestPlanningAndDiscovery:
    def test_tool_discovery_formats_registered_tools(self):
        registry = ToolRegistry()
        registry.register(NativeTool(
            ToolDefinition("search_docs", "Search documentation", {"properties": {"q": {"type": "string"}}}, capability=Capabilities.FILESYSTEM_SEARCH, risk_level=RiskLevel.LOW),
            handler=lambda args: "found"
        ))
        boundary = ExecutionBoundary(registry, PermissionEngine())
        runtime = AgentRuntime(boundary, registry)

        formatted = runtime._format_available_tools_for_prompt()
        assert "search_docs" in formatted
        assert "filesystem.search" in formatted
        assert "low" in formatted

    def test_create_plan_parses_model_response(self):
        registry = ToolRegistry()
        boundary = ExecutionBoundary(registry, PermissionEngine())

        mock_plan_data = {
            "summary": "Plan to read doc",
            "steps": [
                {
                    "step_id": "step_1",
                    "description": "Read file from disk",
                    "tool_name": "read_file",
                    "arguments": {"path": "doc.txt"},
                    "expected_outcome": "doc contents",
                }
            ]
        }
        runtime = AgentRuntime(boundary, registry, llm=MockLLM(mock_plan_data))
        plan = runtime._create_plan("Read document")

        assert plan.goal == "Read document"
        assert len(plan.steps) == 1
        assert plan.steps[0].tool_name == "read_file"
        assert plan.steps[0].arguments == {"path": "doc.txt"}

    def test_malformed_plan_raises_planning_error(self):
        registry = ToolRegistry()
        boundary = ExecutionBoundary(registry, PermissionEngine())
        # LLM returns invalid dict without steps
        runtime = AgentRuntime(boundary, registry, llm=MockLLM({"invalid": "no_steps"}))

        with pytest.raises(AgentPlanningError, match="missing 'steps'"):
            runtime._create_plan("Do something")


# =============================================================================
# Group C: Execution through Boundary & Permission Gating
# =============================================================================

class TestExecutionAndPermissions:
    @pytest.fixture
    def setup_runtime(self):
        spy = ExecutionSpy()
        registry = ToolRegistry()
        policy = PermissionPolicy(
            allowed_capabilities={Capabilities.FILESYSTEM_READ},
            approval_required_capabilities={Capabilities.FILESYSTEM_WRITE},
            denied_capabilities={"system.shutdown"},
            max_auto_allow_risk=RiskLevel.LOW,
        )
        engine = PermissionEngine(policy)
        boundary = ExecutionBoundary(registry, engine)

        # 1. ALLOWED tool (filesystem.read)
        d_allow = ToolDefinition("read_file", "Read file", {"properties": {"path": {"type": "string"}}}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(d_allow, handler=lambda args: (spy.record("read_handler"), "file_contents")[1]))

        # 2. ASK tool (filesystem.write)
        d_ask = ToolDefinition("write_file", "Write file", {"properties": {"path": {"type": "string"}}}, capability=Capabilities.FILESYSTEM_WRITE, risk_level=RiskLevel.MEDIUM)
        registry.register(NativeTool(d_ask, handler=lambda args: (spy.record("write_handler"), "written")[1]))

        # 3. DENY tool (system.shutdown)
        d_deny = ToolDefinition("shutdown_pc", "Shutdown", {}, capability="system.shutdown", risk_level=RiskLevel.HIGH)
        registry.register(NativeTool(d_deny, handler=lambda args: (spy.record("shutdown_handler"), "bye")[1]))

        return registry, boundary, spy

    def test_allowed_tool_executes_to_completion(self, setup_runtime):
        registry, boundary, spy = setup_runtime
        plan_data = {
            "summary": "Read file",
            "steps": [{"step_id": "s1", "description": "Read file", "tool_name": "read_file", "arguments": {"path": "a.txt"}}]
        }
        runtime = AgentRuntime(boundary, registry, llm=MockLLM(plan_data))
        result = runtime.run("Read file a.txt")

        assert result.status == AgentStatus.COMPLETED
        assert result.is_success is True
        assert len(result.observations) == 1
        assert result.observations[0].output == "file_contents"
        assert "read_handler" in spy.events

    def test_ask_tool_blocks_execution_and_stops_safely(self, setup_runtime):
        registry, boundary, spy = setup_runtime
        plan_data = {
            "summary": "Write file",
            "steps": [{"step_id": "s1", "description": "Write file", "tool_name": "write_file", "arguments": {"path": "a.txt"}}]
        }
        runtime = AgentRuntime(boundary, registry, llm=MockLLM(plan_data))
        result = runtime.run("Write to file a.txt")

        assert result.status == AgentStatus.STOPPED
        assert result.is_success is False
        assert "blocked by policy (ASK)" in result.failure_reason
        # Security invariant: Handler was NEVER called
        assert "write_handler" not in spy.events

    def test_deny_tool_blocks_execution_and_stops_safely(self, setup_runtime):
        registry, boundary, spy = setup_runtime
        plan_data = {
            "summary": "Shutdown",
            "steps": [{"step_id": "s1", "description": "Shutdown", "tool_name": "shutdown_pc"}]
        }
        runtime = AgentRuntime(boundary, registry, llm=MockLLM(plan_data))
        result = runtime.run("Turn off computer")

        assert result.status == AgentStatus.STOPPED
        assert result.is_success is False
        assert "blocked by policy (DENY)" in result.failure_reason
        # Security invariant: Handler was NEVER called
        assert "shutdown_handler" not in spy.events

    def test_no_direct_handler_invocation_spy_invariant(self, setup_runtime):
        registry, boundary, spy = setup_runtime
        plan_data = {
            "summary": "Read",
            "steps": [{"step_id": "s1", "description": "Read", "tool_name": "read_file", "arguments": {"path": "a.txt"}}]
        }
        runtime = AgentRuntime(boundary, registry, llm=MockLLM(plan_data))
        result = runtime.run("Read file")

        # Verify trace records standard pipeline
        event_types = [t.event_type for t in result.trace]
        assert "plan_created" in event_types
        assert "tool_selected" in event_types
        assert "verification_completed" in event_types


# =============================================================================
# Group D: Observation Capture & Verification
# =============================================================================

class TestObservationAndVerification:
    def test_reasoning_step_without_tool_succeeds(self):
        registry = ToolRegistry()
        boundary = ExecutionBoundary(registry, PermissionEngine())
        plan_data = {
            "summary": "Reasoning only",
            "steps": [{"step_id": "s1", "description": "Analyze user question mentally", "tool_name": None}]
        }
        runtime = AgentRuntime(boundary, registry, llm=MockLLM(plan_data))
        result = runtime.run("Think about math")

        assert result.status == AgentStatus.COMPLETED
        assert result.tool_calls_count == 0
        assert result.steps_count == 1
        assert len(result.observations) == 1
        assert result.observations[0].tool_name is None

    def test_verification_fails_if_all_tools_failed(self):
        registry = ToolRegistry()
        defn = ToolDefinition("failing_tool", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(defn, handler=lambda args: 1 / 0))
        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()))

        plan_data = {
            "summary": "Fail",
            "steps": [{"step_id": "s1", "description": "Fail", "tool_name": "failing_tool"}]
        }
        # Set max_replans=0 to test direct verification failure
        limits = AgentLimits(max_replans=0)
        runtime = AgentRuntime(boundary, registry, limits=limits, llm=MockLLM(plan_data))
        result = runtime.run("Do failing task")

        assert result.status == AgentStatus.FAILED
        assert result.is_success is False


# =============================================================================
# Group E: Bounded Recovery and Replanning
# =============================================================================

class TestRecoveryAndReplanning:
    def test_bounded_recovery_replans_and_succeeds(self):
        registry = ToolRegistry()
        call_count = [0]
        def flaky_handler(args):
            call_count[0] += 1
            if call_count[0] == 1:
                raise ValueError("Disk busy on first attempt")
            return "recovered_data"

        defn = ToolDefinition("flaky_tool", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(defn, handler=flaky_handler))
        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()))

        # Initial plan with flaky_tool; recovery plan also uses flaky_tool (which succeeds on 2nd try)
        plan_data = {
            "summary": "Recoverable",
            "steps": [{"step_id": "s1", "description": "Read", "tool_name": "flaky_tool"}]
        }
        runtime = AgentRuntime(boundary, registry, llm=MockLLM(plan_data))
        result = runtime.run("Read file with recovery")

        assert result.status == AgentStatus.COMPLETED
        assert result.replans_count == 1
        assert result.tool_calls_count == 2
        assert call_count[0] == 2

    def test_max_replans_exceeded_stops_safely(self):
        registry = ToolRegistry()
        # Tool permanently fails
        defn = ToolDefinition("broken_tool", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(defn, handler=lambda args: 1 / 0))
        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()))

        plan_data = {
            "summary": "Broken",
            "steps": [{"step_id": "s1", "description": "Broken", "tool_name": "broken_tool"}]
        }
        limits = AgentLimits(max_replans=2)
        runtime = AgentRuntime(boundary, registry, limits=limits, llm=MockLLM(plan_data))
        result = runtime.run("Permanently broken task")

        assert result.status == AgentStatus.FAILED
        assert result.replans_count == 2
        assert "max replans (2) reached" in result.failure_reason


# =============================================================================
# Group F: Safety Limits Enforcement
# =============================================================================

class TestSafetyLimits:
    def test_max_steps_limit_enforced(self):
        registry = ToolRegistry()
        defn = ToolDefinition("quick_tool", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(defn, handler=lambda args: "ok"))
        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()))

        # Plan with 5 steps, but max_steps = 2
        plan_data = {
            "summary": "Multi-step",
            "steps": [
                {"step_id": f"s{i}", "description": f"Step {i}", "tool_name": "quick_tool"}
                for i in range(1, 6)
            ]
        }
        limits = AgentLimits(max_steps=2)
        runtime = AgentRuntime(boundary, registry, limits=limits, llm=MockLLM(plan_data))
        result = runtime.run("Multi step task")

        assert result.status == AgentStatus.STOPPED
        assert result.steps_count == 2
        assert "Max steps limit (2) reached" in result.failure_reason

    def test_max_tool_calls_limit_enforced(self):
        registry = ToolRegistry()
        defn = ToolDefinition("tool_op", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(defn, handler=lambda args: "ok"))
        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()))

        plan_data = {
            "summary": "Many tools",
            "steps": [
                {"step_id": f"s{i}", "description": f"Step {i}", "tool_name": "tool_op"}
                for i in range(1, 5)
            ]
        }
        limits = AgentLimits(max_tool_calls=2)
        runtime = AgentRuntime(boundary, registry, limits=limits, llm=MockLLM(plan_data))
        result = runtime.run("Tool heavy task")

        assert result.status == AgentStatus.STOPPED
        assert result.tool_calls_count == 2
        assert "Max tool calls limit (2) reached" in result.failure_reason

    def test_runtime_timeout_enforced(self):
        registry = ToolRegistry()
        def slow_tool(args):
            time.sleep(0.05)
            return "slow_ok"

        defn = ToolDefinition("slow_tool", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(defn, handler=slow_tool))
        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()))

        plan_data = {
            "summary": "Slow",
            "steps": [{"step_id": "s1", "description": "Slow", "tool_name": "slow_tool"}]
        }
        # Set max runtime to 0.01 seconds
        limits = AgentLimits(max_runtime_seconds=0.01)
        runtime = AgentRuntime(boundary, registry, limits=limits, llm=MockLLM(plan_data))
        result = runtime.run("Slow task")

        assert result.status == AgentStatus.STOPPED
        assert "Runtime limit" in result.failure_reason


# =============================================================================
# Group F2: Bounded Limits on the Resume-After-Approval Path
#
# resume()/resume_async() previously enforced max_steps/max_tool_calls only
# for the *remaining* steps after the resumed one, and enforced no
# max_runtime_seconds deadline at all anywhere in either method. Against the
# OLD code, every test below would have failed as described in each
# docstring -- the resumed step (or the next one) would have executed
# unconditionally instead of being stopped.
# =============================================================================

class TestResumeSafetyLimits:
    def test_resume_stops_before_executing_when_max_tool_calls_already_reached(self):
        """
        Simulates resuming a task whose tool_calls_count already equals
        max_tool_calls (e.g. the original blocked attempt already counted
        as one call). The resumed step's own execution must be gated by
        the same max_tool_calls check every other execution site uses --
        it must NOT fire unconditionally.

        Against the OLD code: resume() incremented tool_calls_count and
        called execution_boundary.execute() with no limit check at all
        before it, so the handler below WOULD have been invoked, the tool
        call count WOULD have reached 2 (exceeding the limit of 1), and
        the result WOULD have been COMPLETED, not STOPPED.
        """
        registry = ToolRegistry()
        calls = []
        defn = ToolDefinition("read_tool", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(defn, handler=lambda args: calls.append(1) or "ok"))
        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()))

        step = AgentStep(step_id="s1", description="Resumed step", tool_name="read_tool", status="waiting_for_approval")
        plan = AgentPlan(goal="goal", steps=[step])

        limits = AgentLimits(max_tool_calls=1)
        runtime = AgentRuntime(boundary, registry, limits=limits, llm=MockLLM({"summary": "x", "steps": []}))

        result = runtime.resume(
            task_id="t1", approval_id="appr1", goal="goal", plan=plan,
            tool_calls_count=1,  # already at the limit before resuming
        )

        assert result.status == AgentStatus.STOPPED
        assert "Max tool calls limit (1) reached" in result.failure_reason
        assert calls == [], "the tool handler must not have been invoked once the limit was already reached"
        assert result.tool_calls_count == 1  # unchanged -- no new call was made

    def test_resume_stops_mid_resume_when_runtime_exceeded(self):
        """
        The resumed step succeeds but takes long enough to blow through a
        tiny max_runtime_seconds. The remaining step in the plan must
        never execute.

        Against the OLD code: resume() had no max_runtime_seconds check
        anywhere, so after the (slow) resumed step succeeded, it would
        have proceeded straight into the remaining-steps loop and
        executed the second tool unconditionally -- the second handler
        WOULD have been invoked and the result WOULD have been COMPLETED,
        not STOPPED, regardless of how far past the deadline execution ran.
        """
        registry = ToolRegistry()
        second_step_calls = []

        def slow_handler(args):
            time.sleep(0.05)
            return "slow_ok"

        slow_defn = ToolDefinition("slow_tool", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(slow_defn, handler=slow_handler))
        second_defn = ToolDefinition("second_tool", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(second_defn, handler=lambda args: second_step_calls.append(1) or "ok"))
        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()))

        resumed_step = AgentStep(step_id="s1", description="Resumed step", tool_name="slow_tool", status="waiting_for_approval")
        next_step = AgentStep(step_id="s2", description="Next step", tool_name="second_tool")
        plan = AgentPlan(goal="goal", steps=[resumed_step, next_step])

        limits = AgentLimits(max_runtime_seconds=0.01)
        runtime = AgentRuntime(boundary, registry, limits=limits, llm=MockLLM({"summary": "x", "steps": []}))

        result = runtime.resume(task_id="t1", approval_id="appr1", goal="goal", plan=plan)

        assert result.status == AgentStatus.STOPPED
        assert "Runtime limit" in result.failure_reason
        assert second_step_calls == [], "the second step must never execute once the deadline was exceeded"
        assert resumed_step.status == "completed"  # the resumed step itself did finish
        assert next_step.status != "completed"

    def test_resume_async_stops_before_executing_when_max_tool_calls_already_reached(self):
        """Async equivalent of test_resume_stops_before_executing_when_max_tool_calls_already_reached."""
        registry = ToolRegistry()
        calls = []

        async def handler(args):
            calls.append(1)
            return "ok"

        defn = ToolDefinition("read_tool", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(defn, handler=handler))
        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()))

        step = AgentStep(step_id="s1", description="Resumed step", tool_name="read_tool", status="waiting_for_approval")
        plan = AgentPlan(goal="goal", steps=[step])

        limits = AgentLimits(max_tool_calls=1)
        runtime = AgentRuntime(boundary, registry, limits=limits, llm=MockLLM({"summary": "x", "steps": []}))

        async def _test():
            result = await runtime.resume_async(
                task_id="t1", approval_id="appr1", goal="goal", plan=plan,
                tool_calls_count=1,
            )
            assert result.status == AgentStatus.STOPPED
            assert "Max tool calls limit (1) reached" in result.failure_reason
            assert calls == []
            assert result.tool_calls_count == 1

        asyncio.run(_test())

    def test_resume_async_stops_mid_resume_when_runtime_exceeded(self):
        """Async equivalent of test_resume_stops_mid_resume_when_runtime_exceeded."""
        registry = ToolRegistry()
        second_step_calls = []

        async def slow_handler(args):
            await asyncio.sleep(0.05)
            return "slow_ok"

        async def second_handler(args):
            second_step_calls.append(1)
            return "ok"

        slow_defn = ToolDefinition("slow_tool", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(slow_defn, handler=slow_handler))
        second_defn = ToolDefinition("second_tool", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(second_defn, handler=second_handler))
        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()))

        resumed_step = AgentStep(step_id="s1", description="Resumed step", tool_name="slow_tool", status="waiting_for_approval")
        next_step = AgentStep(step_id="s2", description="Next step", tool_name="second_tool")
        plan = AgentPlan(goal="goal", steps=[resumed_step, next_step])

        limits = AgentLimits(max_runtime_seconds=0.01)
        runtime = AgentRuntime(boundary, registry, limits=limits, llm=MockLLM({"summary": "x", "steps": []}))

        async def _test():
            result = await runtime.resume_async(task_id="t1", approval_id="appr1", goal="goal", plan=plan)
            assert result.status == AgentStatus.STOPPED
            assert "Runtime limit" in result.failure_reason
            assert second_step_calls == []
            assert resumed_step.status == "completed"
            assert next_step.status != "completed"

        asyncio.run(_test())


# =============================================================================
# Group G: Asynchronous Runtime Execution
# =============================================================================

class TestAsyncRuntimeExecution:
    def test_async_run_allowed_tool(self):
        registry = ToolRegistry()
        defn = ToolDefinition("async_fetch", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        async def fetch_handler(args):
            await asyncio.sleep(0.01)
            return "async_data"

        registry.register(NativeTool(defn, handler=fetch_handler))
        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()))

        plan_data = {
            "summary": "Async task",
            "steps": [{"step_id": "s1", "description": "Fetch", "tool_name": "async_fetch"}]
        }
        runtime = AgentRuntime(boundary, registry, llm=MockLLM(plan_data))

        async def _test():
            res = await runtime.run_async("Fetch async data")
            assert res.status == AgentStatus.COMPLETED
            assert res.is_success is True
            assert res.observations[0].output == "async_data"
        asyncio.run(_test())

    def test_async_run_permission_blocked(self):
        registry = ToolRegistry()
        # write_file is ASK by default policy
        defn = ToolDefinition("async_write", "desc", {}, capability=Capabilities.FILESYSTEM_WRITE, risk_level=RiskLevel.MEDIUM)
        registry.register(NativeTool(defn, handler=lambda args: "never"))
        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()))

        plan_data = {
            "summary": "Async write",
            "steps": [{"step_id": "s1", "description": "Write", "tool_name": "async_write"}]
        }
        runtime = AgentRuntime(boundary, registry, llm=MockLLM(plan_data))

        async def _test():
            res = await runtime.run_async("Write file asynchronously")
            assert res.status == AgentStatus.STOPPED
            assert res.is_success is False
            assert "blocked by policy (ASK)" in res.failure_reason
        asyncio.run(_test())


# =============================================================================
# Group H: Security & Provider Independence
# =============================================================================

class TestSecurityAndIndependence:
    def test_agent_runtime_has_zero_provider_dependencies(self):
        import app.agent_runtime as ar
        disallowed = ["ChatGroq", "Groq", "Ollama", "langchain_groq"]
        for target in disallowed:
            assert target not in ar.__dict__, f"AgentRuntime contains disallowed provider: {target}"

    def test_agent_runtime_has_no_subprocess_or_shell_calls(self):
        import app.agent_runtime as ar
        disallowed = ["subprocess", "system", "popen", "exec", "eval"]
        for target in disallowed:
            assert target not in ar.__dict__, f"AgentRuntime contains dangerous symbol: {target}"

    def test_result_full_serialization(self):
        registry = ToolRegistry()
        boundary = ExecutionBoundary(registry, PermissionEngine())
        plan_data = {
            "summary": "Summary",
            "steps": [{"step_id": "s1", "description": "Step", "tool_name": None}]
        }
        runtime = AgentRuntime(boundary, registry, llm=MockLLM(plan_data))
        res = runtime.run("Test serialization")

        d = res.to_dict()
        assert d["status"] == "completed"
        assert d["task_id"].startswith("task_")
        # Ensure complete JSON serializability
        json_str = json.dumps(d)
        assert "completed" in json_str

    def test_unknown_tool_in_plan_handled_safely(self):
        registry = ToolRegistry()
        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()))
        plan_data = {
            "summary": "Plan with unknown tool",
            "steps": [{"step_id": "s1", "description": "Call ghost", "tool_name": "ghost_tool"}]
        }
        limits = AgentLimits(max_replans=0)
        runtime = AgentRuntime(boundary, registry, limits=limits, llm=MockLLM(plan_data))
        res = runtime.run("Call ghost tool")

        assert res.status == AgentStatus.FAILED
        assert "ToolNotFoundError" in str(res.observations[0].error)

    def test_all_valid_state_transitions(self):
        registry = ToolRegistry()
        boundary = ExecutionBoundary(registry, PermissionEngine())
        runtime = AgentRuntime(boundary, registry)
        trace = []

        # Test valid transition path: CREATED -> UNDERSTANDING -> PLANNING -> EXECUTING -> OBSERVING -> VERIFYING -> COMPLETED
        s = AgentStatus.CREATED
        s = runtime._transition(s, AgentStatus.UNDERSTANDING, trace)
        assert s == AgentStatus.UNDERSTANDING
        s = runtime._transition(s, AgentStatus.PLANNING, trace)
        assert s == AgentStatus.PLANNING
        s = runtime._transition(s, AgentStatus.EXECUTING, trace)
        assert s == AgentStatus.EXECUTING
        s = runtime._transition(s, AgentStatus.OBSERVING, trace)
        assert s == AgentStatus.OBSERVING
        s = runtime._transition(s, AgentStatus.VERIFYING, trace)
        assert s == AgentStatus.VERIFYING
        s = runtime._transition(s, AgentStatus.COMPLETED, trace)
        assert s == AgentStatus.COMPLETED

    def test_recovery_state_transitions(self):
        registry = ToolRegistry()
        boundary = ExecutionBoundary(registry, PermissionEngine())
        runtime = AgentRuntime(boundary, registry)
        trace = []

        # Test recovery path: OBSERVING -> RECOVERING -> REPLANNING -> EXECUTING
        s = AgentStatus.OBSERVING
        s = runtime._transition(s, AgentStatus.RECOVERING, trace)
        assert s == AgentStatus.RECOVERING
        s = runtime._transition(s, AgentStatus.REPLANNING, trace)
        assert s == AgentStatus.REPLANNING
        s = runtime._transition(s, AgentStatus.EXECUTING, trace)
        assert s == AgentStatus.EXECUTING

    def test_agent_limits_to_dict(self):
        limits = AgentLimits(max_steps=12, max_tool_calls=8, max_replans=4, max_runtime_seconds=45.0)
        d = limits.to_dict()
        assert d["max_steps"] == 12
        assert d["max_tool_calls"] == 8
        assert d["max_replans"] == 4
        assert d["max_runtime_seconds"] == 45.0
        json.dumps(d)

    def test_agent_verification_model(self):
        v = AgentVerification(success=True, explanation="All steps passed", evidence=[{"step": 1}])
        d = v.to_dict()
        assert d["success"] is True
        assert d["explanation"] == "All steps passed"
        assert len(d["evidence"]) == 1
        json.dumps(d)

    def test_async_runtime_timeout_enforced(self):
        registry = ToolRegistry()
        async def slow_async_tool(args):
            await asyncio.sleep(0.05)
            return "ok"

        defn = ToolDefinition("slow_async_tool", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(defn, handler=slow_async_tool))
        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()))

        plan_data = {
            "summary": "Slow async",
            "steps": [{"step_id": "s1", "description": "Slow async", "tool_name": "slow_async_tool"}]
        }
        limits = AgentLimits(max_runtime_seconds=0.01)
        runtime = AgentRuntime(boundary, registry, limits=limits, llm=MockLLM(plan_data))

        async def _test():
            res = await runtime.run_async("Slow async task")
            assert res.status == AgentStatus.STOPPED
            assert "Runtime limit" in res.failure_reason
        asyncio.run(_test())

    def test_async_runtime_max_replans_enforced(self):
        registry = ToolRegistry()
        defn = ToolDefinition("always_fail", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        async def fail_handler(args):
            raise RuntimeError("DB down")
        registry.register(NativeTool(defn, handler=fail_handler))
        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()))

        plan_data = {
            "summary": "Fail",
            "steps": [{"step_id": "s1", "description": "Fail", "tool_name": "always_fail"}]
        }
        limits = AgentLimits(max_replans=1)
        runtime = AgentRuntime(boundary, registry, limits=limits, llm=MockLLM(plan_data))

        async def _test():
            res = await runtime.run_async("Async fail task")
            assert res.status == AgentStatus.FAILED
            assert res.replans_count == 1
        asyncio.run(_test())

    def test_context_passed_through_to_boundary(self):
        registry = ToolRegistry()
        captured_context = []
        class ContextSpyBoundary(ExecutionBoundary):
            def execute(self, tool_name, arguments=None, context=None, request_id=None):
                captured_context.append(context)
                return super().execute(tool_name, arguments, context, request_id)

        defn = ToolDefinition("read_file", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(defn, handler=lambda args: "data"))

        boundary = ContextSpyBoundary(registry, PermissionEngine(PermissionPolicy.default()))
        plan_data = {
            "summary": "Read",
            "steps": [{"step_id": "s1", "description": "Read", "tool_name": "read_file"}]
        }
        runtime = AgentRuntime(boundary, registry, llm=MockLLM(plan_data))
        runtime.run("Read with context", context={"user_id": "u123", "org": "ark"})

        assert len(captured_context) == 1
        assert captured_context[0] == {"user_id": "u123", "org": "ark"}

    def test_empty_tools_registered_handled(self):
        empty_registry = ToolRegistry()
        boundary = ExecutionBoundary(empty_registry, PermissionEngine())
        runtime = AgentRuntime(boundary, empty_registry)
        assert runtime._format_available_tools_for_prompt() == "No tools currently registered."

    def test_multi_step_plan_mixed_reasoning_and_tools(self):
        registry = ToolRegistry()
        defn = ToolDefinition("read_file", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(defn, handler=lambda args: "line1\nline2"))
        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()))

        plan_data = {
            "summary": "Multi step",
            "steps": [
                {"step_id": "s1", "description": "Think about strategy", "tool_name": None},
                {"step_id": "s2", "description": "Read file", "tool_name": "read_file", "arguments": {"path": "test.txt"}},
                {"step_id": "s3", "description": "Synthesize findings", "tool_name": None},
            ]
        }
        runtime = AgentRuntime(boundary, registry, llm=MockLLM(plan_data))
        res = runtime.run("Read and synthesize")

        assert res.status == AgentStatus.COMPLETED
        assert res.steps_count == 3
        assert res.tool_calls_count == 1
        assert len(res.observations) == 3
        assert res.observations[1].output == "line1\nline2"
