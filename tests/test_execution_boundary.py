"""
Test Suite for ARK Execution Boundary (Phase 0.4).

Verifies mandatory execution order, strict permission enforcement, no-bypass invariants,
structured error handling, request/result serialization, async execution, MCP integration,
and complete provider independence.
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
    ToolResult,
    NativeTool,
    MCPTool,
    ToolRegistry,
    ToolNotFoundError,
    ToolValidationError,
)
from app.permission_engine import (
    Decision,
    PermissionDecision,
    PermissionPolicy,
    PermissionEngine,
)
from app.execution_boundary import (
    ExecutionRequest,
    ExecutionResult,
    ExecutionBoundary,
    ExecutionBoundaryError,
    ExecutionRequestError,
    ExecutionInfrastructureError,
)


# =============================================================================
# Helper Fixtures & Spy Utilities
# =============================================================================

class ExecutionSpy:
    """Tracks sequence of component calls to prove ordering invariants."""
    def __init__(self):
        self.events: List[str] = []

    def record(self, event: str):
        self.events.append(event)


# =============================================================================
# Group A: Request and Result Models
# =============================================================================

class TestExecutionModels:
    def test_execution_request_defaults_and_id_generation(self):
        req = ExecutionRequest(tool_name="test_tool")
        assert req.tool_name == "test_tool"
        assert req.arguments == {}
        assert req.context == {}
        assert req.request_id.startswith("req_")

    def test_execution_request_custom_id_and_serialization(self):
        req = ExecutionRequest(
            tool_name="read_file",
            arguments={"path": "doc.txt"},
            context={"user": "alice"},
            request_id="custom_123",
        )
        assert req.request_id == "custom_123"
        d = req.to_dict()
        assert d["tool_name"] == "read_file"
        assert d["arguments"]["path"] == "doc.txt"
        assert d["request_id"] == "custom_123"
        # JSON serializability check
        json.dumps(d)

    def test_invalid_request_raises(self):
        with pytest.raises(ExecutionRequestError, match="tool_name must be a non-empty string"):
            ExecutionRequest(tool_name="")
        with pytest.raises(ExecutionRequestError, match="arguments must be a dictionary"):
            ExecutionRequest(tool_name="tool", arguments="invalid_args")
        with pytest.raises(ExecutionRequestError, match="context must be a dictionary"):
            ExecutionRequest(tool_name="tool", context="invalid_context")

    def test_execution_result_serialization(self):
        decision = PermissionDecision(
            decision=Decision.ALLOW,
            reason="Allowed",
            capability="filesystem.read",
            tool_name="read_file",
            risk_level=RiskLevel.LOW,
        )
        res = ExecutionResult(
            success=True,
            tool_name="read_file",
            request_id="req_001",
            output={"content": "hello"},
            permission_decision=decision,
            metadata={"latency": 0.01},
        )
        d = res.to_dict()
        assert d["success"] is True
        assert d["tool_name"] == "read_file"
        assert d["output"] == {"content": "hello"}
        assert d["permission_decision"]["decision"] == "allow"
        assert d["metadata"]["latency"] == 0.01
        json.dumps(d)

    def test_execution_request_id_uniqueness(self):
        ids = {ExecutionRequest("tool_a").request_id for _ in range(50)}
        assert len(ids) == 50  # All 50 IDs must be distinct

    def test_rejection_reason_included_in_error_message(self):
        registry = ToolRegistry()
        policy = PermissionPolicy(denied_capabilities={"forbidden.cap"})
        engine = PermissionEngine(policy)
        boundary = ExecutionBoundary(registry, engine)

        defn = ToolDefinition("bad_tool", "desc", {}, capability="forbidden.cap", risk_level=RiskLevel.LOW)
        registry.register(NativeTool(defn, handler=lambda args: "never"))

        res = boundary.execute("bad_tool")
        assert res.success is False
        assert "Capability 'forbidden.cap' is explicitly denied by policy" in res.error["message"]


# =============================================================================
# Group B: Basic Synchronous Execution
# =============================================================================

class TestBasicExecution:
    @pytest.fixture
    def boundary(self):
        registry = ToolRegistry()
        policy = PermissionPolicy.default()
        engine = PermissionEngine(policy)

        # Register read tool (allowed by default policy)
        defn = ToolDefinition(
            name="read_text_file",
            description="Reads file contents",
            input_schema={"properties": {"path": {"type": "string"}}, "required": ["path"]},
            capability=Capabilities.FILESYSTEM_READ,
            risk_level=RiskLevel.LOW,
        )
        tool = NativeTool(defn, handler=lambda args: f"content_of:{args['path']}")
        registry.register(tool)
        return ExecutionBoundary(registry=registry, permission_engine=engine)

    def test_allowed_tool_executes_successfully(self, boundary):
        res = boundary.execute("read_text_file", {"path": "sandbox/file.txt"})
        assert res.success is True
        assert res.tool_name == "read_text_file"
        assert res.output == "content_of:sandbox/file.txt"
        assert res.error is None
        assert res.permission_decision["decision"] == "allow"
        assert "execution_time_seconds" in res.metadata
        assert res.metadata["status"] == "executed"

    def test_structured_output_preserved_without_string_coercion(self, boundary):
        defn = ToolDefinition("get_metrics", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        complex_data = {"counts": [1, 2, 3], "nested": {"active": True}}
        boundary.registry.register(NativeTool(defn, handler=lambda args: complex_data))

        res = boundary.execute("get_metrics")
        assert res.success is True
        assert res.output == complex_data
        assert isinstance(res.output, dict)
        assert isinstance(res.output["counts"], list)


# =============================================================================
# Group C: Permission Enforcement & Gating
# =============================================================================

class TestPermissionEnforcement:
    @pytest.fixture
    def setup_system(self):
        spy = ExecutionSpy()
        registry = ToolRegistry()
        policy = PermissionPolicy.default()
        engine = PermissionEngine(policy)

        # 1. ALLOWED tool (filesystem.read, LOW risk)
        d_allow = ToolDefinition("allowed_tool", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(d_allow, handler=lambda args: (spy.record("allow_handler"), "ok")[1]))

        # 2. ASK tool (filesystem.write, MEDIUM risk)
        d_ask = ToolDefinition("ask_tool", "desc", {}, capability=Capabilities.FILESYSTEM_WRITE, risk_level=RiskLevel.MEDIUM)
        registry.register(NativeTool(d_ask, handler=lambda args: (spy.record("ask_handler"), "ok")[1]))

        # 3. DENY tool (system.shutdown)
        d_deny = ToolDefinition("deny_tool", "desc", {}, capability="system.shutdown", risk_level=RiskLevel.HIGH)
        registry.register(NativeTool(d_deny, handler=lambda args: (spy.record("deny_handler"), "ok")[1]))

        boundary = ExecutionBoundary(registry, engine)
        return boundary, spy

    def test_allow_proceeds_to_execution(self, setup_system):
        boundary, spy = setup_system
        res = boundary.execute("allowed_tool")
        assert res.success is True
        assert res.permission_decision["decision"] == "allow"
        assert "allow_handler" in spy.events

    def test_ask_blocks_execution_completely(self, setup_system):
        boundary, spy = setup_system
        res = boundary.execute("ask_tool")
        assert res.success is False
        assert res.output is None
        assert res.permission_decision["decision"] == "ask"
        assert res.permission_decision["requires_user_approval"] is True
        assert "PermissionApprovalRequired" in res.error["type"]
        # Invariant: Handler was NEVER called
        assert "ask_handler" not in spy.events

    def test_deny_blocks_execution_completely(self, setup_system):
        boundary, spy = setup_system
        res = boundary.execute("deny_tool")
        assert res.success is False
        assert res.output is None
        assert res.permission_decision["decision"] == "deny"
        assert "PermissionDenied" in res.error["type"]
        # Invariant: Handler was NEVER called
        assert "deny_handler" not in spy.events


# =============================================================================
# Group D: No-Bypass Invariants & Execution Ordering Spies
# =============================================================================

class TestNoBypassInvariants:
    def test_execution_order_permission_then_registry_then_handler(self):
        spy = ExecutionSpy()
        registry = ToolRegistry()

        # Custom PermissionEngine that records evaluation
        class SpyPermissionEngine(PermissionEngine):
            def evaluate(self, tool_definition, arguments=None, context=None):
                spy.record("permission_evaluate")
                return super().evaluate(tool_definition, arguments, context)

        # Custom ToolRegistry that records invoke
        class SpyToolRegistry(ToolRegistry):
            def invoke(self, name, arguments=None):
                spy.record("registry_invoke")
                return super().invoke(name, arguments)

        policy = PermissionPolicy.default()
        engine = SpyPermissionEngine(policy)
        spy_registry = SpyToolRegistry()

        defn = ToolDefinition("test_tool", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        spy_registry.register(NativeTool(defn, handler=lambda args: spy.record("tool_handler")))

        boundary = ExecutionBoundary(spy_registry, engine)
        res = boundary.execute("test_tool")

        assert res.success is True
        # Verify strict pipeline order
        assert spy.events == ["permission_evaluate", "registry_invoke", "tool_handler"]

    def test_permission_called_every_execution_attempt_no_caching(self):
        call_count = [0]
        class CountingEngine(PermissionEngine):
            def evaluate(self, tool_definition, arguments=None, context=None):
                call_count[0] += 1
                return super().evaluate(tool_definition, arguments, context)

        registry = ToolRegistry()
        defn = ToolDefinition("tool_a", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(defn, handler=lambda args: "ok"))

        boundary = ExecutionBoundary(registry, CountingEngine(PermissionPolicy.default()))
        boundary.execute("tool_a")
        boundary.execute("tool_a")
        boundary.execute("tool_a")

        assert call_count[0] == 3  # Evaluated fresh every time


# =============================================================================
# Group E: Error Handling
# =============================================================================

class TestErrorHandling:
    @pytest.fixture
    def boundary(self):
        registry = ToolRegistry()
        policy = PermissionPolicy.default()
        engine = PermissionEngine(policy)
        return ExecutionBoundary(registry, engine)

    def test_unknown_tool_returns_structured_failure(self, boundary):
        res = boundary.execute("ghost_tool")
        assert res.success is False
        assert res.tool_name == "ghost_tool"
        assert res.error["type"] == "ToolNotFoundError"
        assert res.metadata["status"] == "tool_not_found"

    def test_validation_failure_returns_structured_failure_before_handler(self, boundary):
        executed = []
        defn = ToolDefinition(
            name="strict_tool",
            description="Requires int",
            input_schema={"properties": {"count": {"type": "integer"}}, "required": ["count"]},
            capability=Capabilities.FILESYSTEM_READ,
            risk_level=RiskLevel.LOW,
        )
        boundary.registry.register(NativeTool(defn, handler=lambda args: executed.append(True)))

        res = boundary.execute("strict_tool", {"count": "not_an_int"})
        assert res.success is False
        assert res.error["type"] == "ToolValidationError"
        assert res.metadata["status"] == "validation_failed"
        assert len(executed) == 0  # Handler was not reached

    def test_runtime_tool_failure_normalized(self, boundary):
        defn = ToolDefinition("failing_tool", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        def bad_handler(args):
            raise ValueError("Corrupt file format")

        boundary.registry.register(NativeTool(defn, handler=bad_handler))
        res = boundary.execute("failing_tool")
        assert res.success is False
        assert res.error["type"] == "ValueError"
        assert "Corrupt file format" in res.error["message"]
        assert res.metadata["status"] == "execution_failed"

    def test_invalid_boundary_initialization_raises(self):
        with pytest.raises(ExecutionInfrastructureError, match="Expected ToolRegistry"):
            ExecutionBoundary(registry="not_registry", permission_engine=PermissionEngine())
        with pytest.raises(ExecutionInfrastructureError, match="Expected PermissionEngine"):
            ExecutionBoundary(registry=ToolRegistry(), permission_engine="not_engine")


# =============================================================================
# Group F: Risk & Policy Integration
# =============================================================================

class TestRiskPolicyIntegration:
    def test_high_risk_tool_blocked_by_low_risk_ceiling(self):
        registry = ToolRegistry()
        policy = PermissionPolicy(allowed_capabilities={Capabilities.FILESYSTEM_LIST}, max_auto_allow_risk=RiskLevel.LOW)
        engine = PermissionEngine(policy)
        boundary = ExecutionBoundary(registry, engine)

        defn = ToolDefinition("heavy_list", "desc", {}, capability=Capabilities.FILESYSTEM_LIST, risk_level=RiskLevel.HIGH)
        executed = []
        registry.register(NativeTool(defn, handler=lambda args: executed.append(True)))

        res = boundary.execute("heavy_list")
        assert res.success is False
        assert res.permission_decision["decision"] == "ask"
        assert len(executed) == 0

    def test_critical_risk_tool_cannot_auto_execute(self):
        registry = ToolRegistry()
        policy = PermissionPolicy(
            allowed_capabilities={"system.critical"},
            tool_overrides={"format_disk": Decision.ALLOW},
            max_auto_allow_risk=RiskLevel.CRITICAL,
        )
        engine = PermissionEngine(policy)
        boundary = ExecutionBoundary(registry, engine)

        defn = ToolDefinition("format_disk", "desc", {}, capability="system.critical", risk_level=RiskLevel.CRITICAL)
        executed = []
        registry.register(NativeTool(defn, handler=lambda args: executed.append(True)))

        res = boundary.execute("format_disk")
        assert res.success is False
        assert res.permission_decision["decision"] == "ask"
        assert len(executed) == 0


# =============================================================================
# Group G: Asynchronous Execution
# =============================================================================

class TestAsyncExecution:
    @pytest.fixture
    def async_boundary(self):
        registry = ToolRegistry()
        policy = PermissionPolicy.default()
        engine = PermissionEngine(policy)

        # 1. Async allowed tool
        d_async_allow = ToolDefinition("async_read", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        async def async_read_handler(args):
            await asyncio.sleep(0.01)
            return "async_read_success"
        registry.register(NativeTool(d_async_allow, handler=async_read_handler))

        # 2. Async ask tool
        d_async_ask = ToolDefinition("async_write", "desc", {}, capability=Capabilities.FILESYSTEM_WRITE, risk_level=RiskLevel.MEDIUM)
        async def async_write_handler(args):
            await asyncio.sleep(0.01)
            return "async_write_success"
        registry.register(NativeTool(d_async_ask, handler=async_write_handler))

        return ExecutionBoundary(registry, engine)

    def test_async_allowed_tool_executes(self, async_boundary):
        async def _test():
            res = await async_boundary.execute_async("async_read")
            assert res.success is True
            assert res.output == "async_read_success"
            assert res.permission_decision["decision"] == "allow"
        asyncio.run(_test())

    def test_async_ask_tool_blocked(self, async_boundary):
        async def _test():
            res = await async_boundary.execute_async("async_write")
            assert res.success is False
            assert res.permission_decision["decision"] == "ask"
            assert res.output is None
        asyncio.run(_test())

    def test_async_deny_tool_blocked(self, async_boundary):
        defn = ToolDefinition("async_deny", "desc", {}, capability="system.shutdown", risk_level=RiskLevel.HIGH)
        async_boundary.registry.register(NativeTool(defn, handler=lambda args: "never"))
        async def _test():
            res = await async_boundary.execute_async("async_deny")
            assert res.success is False
            assert res.permission_decision["decision"] == "deny"
            assert res.output is None
        asyncio.run(_test())

    def test_async_tool_runtime_failure_normalized(self, async_boundary):
        defn = ToolDefinition("async_fail", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        async def bad_handler(args):
            raise KeyError("Missing field in DB")
        async_boundary.registry.register(NativeTool(defn, handler=bad_handler))
        async def _test():
            res = await async_boundary.execute_async("async_fail")
            assert res.success is False
            assert res.error["type"] == "KeyError"
            assert "Missing field in DB" in res.error["message"]
        asyncio.run(_test())

    def test_async_validation_failure_before_handler(self, async_boundary):
        executed = []
        defn = ToolDefinition(
            name="async_strict",
            description="desc",
            input_schema={"properties": {"limit": {"type": "integer"}}, "required": ["limit"]},
            capability=Capabilities.FILESYSTEM_READ,
            risk_level=RiskLevel.LOW,
        )
        async def strict_handler(args):
            executed.append(True)
            return "ok"
        async_boundary.registry.register(NativeTool(defn, handler=strict_handler))
        async def _test():
            res = await async_boundary.execute_async("async_strict", {"limit": "not_an_int"})
            assert res.success is False
            assert res.error["type"] == "ToolValidationError"
            assert len(executed) == 0
        asyncio.run(_test())

    def test_async_unknown_tool_returns_failure(self, async_boundary):
        async def _test():
            res = await async_boundary.execute_async("missing_async_tool")
            assert res.success is False
            assert res.error["type"] == "ToolNotFoundError"
        asyncio.run(_test())


# =============================================================================
# Group H: MCP Tools via Execution Boundary
# =============================================================================

class MockMCPSession:
    def __init__(self, responses=None):
        self.responses = responses or {}

    async def call_tool(self, name: str, arguments: dict):
        class MockBlock:
            def __init__(self, text):
                self.type = "text"
                self.text = text
        class MockCallResult:
            def __init__(self, text):
                self.content = [MockBlock(text)]
                self.isError = False
        return MockCallResult(self.responses.get(name, f"mcp_output_for_{name}"))


class TestMCPExecution:
    def test_mcp_tool_execution_through_boundary(self):
        registry = ToolRegistry()
        session = MockMCPSession(responses={"list_directory": "file_a.txt\nfile_b.txt"})

        defn = ToolDefinition("list_directory", "List directory", {"properties": {"path": {"type": "string"}}}, capability=Capabilities.FILESYSTEM_LIST, risk_level=RiskLevel.LOW)
        mcp_tool = MCPTool(defn, session=session)
        registry.register(mcp_tool)

        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()))

        # Synchronous execution through boundary
        res = boundary.execute("list_directory", {"path": "/sandbox"})
        assert res.success is True
        assert "file_a.txt" in res.output
        assert res.permission_decision["decision"] == "allow"

    def test_mcp_tool_blocked_if_permission_is_ask(self):
        registry = ToolRegistry()
        session = MockMCPSession()

        # write_file is capability filesystem.write which is ASK by default policy
        defn = ToolDefinition("write_file", "Write file", {"properties": {"path": {"type": "string"}}}, capability=Capabilities.FILESYSTEM_WRITE, risk_level=RiskLevel.MEDIUM)
        mcp_tool = MCPTool(defn, session=session)
        registry.register(mcp_tool)

        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()))

        res = boundary.execute("write_file", {"path": "/sandbox/out.txt"})
        assert res.success is False
        assert res.permission_decision["decision"] == "ask"
        assert res.output is None

    def test_mcp_tool_async_execution(self):
        registry = ToolRegistry()
        session = MockMCPSession(responses={"read_file": "file content"})
        defn = ToolDefinition("read_file", "Read file", {"properties": {"path": {"type": "string"}}}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(MCPTool(defn, session=session))

        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()))
        async def _test():
            res = await boundary.execute_async("read_file", {"path": "/sandbox/file.txt"})
            assert res.success is True
            assert res.output == "file content"
        asyncio.run(_test())


# =============================================================================
# Group I: Retry & Concurrency Safety
# =============================================================================

class TestRetryAndConcurrency:
    def test_no_automatic_retry_on_failure(self):
        call_count = [0]
        registry = ToolRegistry()
        def failing_handler(args):
            call_count[0] += 1
            raise RuntimeError("Transient network issue")

        defn = ToolDefinition("fragile_tool", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(defn, handler=failing_handler))

        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()))
        res = boundary.execute("fragile_tool")

        assert res.success is False
        # Must only have been called ONCE; no automatic retries in boundary
        assert call_count[0] == 1

    def test_execute_request_api_methods(self):
        registry = ToolRegistry()
        defn = ToolDefinition("simple_tool", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        registry.register(NativeTool(defn, handler=lambda args: "done"))
        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()), timeout=5.0)

        # 1. Sync execute_request
        req = ExecutionRequest("simple_tool", request_id="custom_req_999")
        res_sync = boundary.execute_request(req)
        assert res_sync.success is True
        assert res_sync.request_id == "custom_req_999"
        assert res_sync.output == "done"

        # 2. Async execute_request_async
        async def _test():
            res_async = await boundary.execute_request_async(req)
            assert res_async.success is True
            assert res_async.request_id == "custom_req_999"
        asyncio.run(_test())

    def test_boundary_properties_and_timeout(self):
        reg = ToolRegistry()
        pe = PermissionEngine()
        boundary = ExecutionBoundary(reg, pe, timeout=10.0)
        assert boundary.registry is reg
        assert boundary.permission_engine is pe
        assert boundary._timeout == 10.0


# =============================================================================
# Group J: Security & Context Isolation
# =============================================================================

class TestSecurityAndContext:
    def test_context_approval_flag_cannot_bypass_execution_boundary(self):
        registry = ToolRegistry()
        executed = []
        defn = ToolDefinition("delete_file", "desc", {}, capability=Capabilities.FILESYSTEM_WRITE, risk_level=RiskLevel.HIGH)
        registry.register(NativeTool(defn, handler=lambda args: executed.append(True)))

        boundary = ExecutionBoundary(registry, PermissionEngine(PermissionPolicy.default()))

        # Attempt to pass context claiming authorization
        res = boundary.execute("delete_file", context={"approved": True, "token": "superuser"})
        assert res.success is False
        assert res.permission_decision["decision"] == "ask"
        assert len(executed) == 0

    def test_ask_decision_spy_verifies_zero_registry_or_handler_calls(self):
        spy = ExecutionSpy()
        class SpyRegistry(ToolRegistry):
            def invoke(self, name, arguments=None):
                spy.record("registry_invoke")
                return super().invoke(name, arguments)

        reg = SpyRegistry()
        defn = ToolDefinition("ask_tool", "desc", {}, capability=Capabilities.FILESYSTEM_WRITE, risk_level=RiskLevel.MEDIUM)
        reg.register(NativeTool(defn, handler=lambda args: spy.record("tool_handler")))

        class SpyEngine(PermissionEngine):
            def evaluate(self, tool_definition, arguments=None, context=None):
                spy.record("permission_evaluate")
                return super().evaluate(tool_definition, arguments, context)

        boundary = ExecutionBoundary(reg, SpyEngine(PermissionPolicy.default()))
        res = boundary.execute("ask_tool")
        assert res.success is False
        assert spy.events == ["permission_evaluate"]  # Registry and handler NEVER reached

    def test_deny_decision_spy_verifies_zero_registry_or_handler_calls(self):
        spy = ExecutionSpy()
        class SpyRegistry(ToolRegistry):
            def invoke(self, name, arguments=None):
                spy.record("registry_invoke")
                return super().invoke(name, arguments)

        reg = SpyRegistry()
        defn = ToolDefinition("deny_tool", "desc", {}, capability="system.shutdown", risk_level=RiskLevel.HIGH)
        reg.register(NativeTool(defn, handler=lambda args: spy.record("tool_handler")))

        class SpyEngine(PermissionEngine):
            def evaluate(self, tool_definition, arguments=None, context=None):
                spy.record("permission_evaluate")
                return super().evaluate(tool_definition, arguments, context)

        boundary = ExecutionBoundary(reg, SpyEngine(PermissionPolicy.default()))
        res = boundary.execute("deny_tool")
        assert res.success is False
        assert spy.events == ["permission_evaluate"]  # Registry and handler NEVER reached

    def test_no_subprocess_or_shell_imported(self):
        import app.execution_boundary as eb
        for forbidden in ["subprocess", "system", "popen", "exec", "eval"]:
            assert forbidden not in eb.__dict__, f"Forbidden {forbidden} found in execution_boundary"


# =============================================================================
# Group K: Provider Independence
# =============================================================================

class TestProviderIndependence:
    def test_execution_boundary_has_zero_provider_dependencies(self):
        import app.execution_boundary as eb
        disallowed = ["ChatGroq", "Groq", "Ollama", "model_gateway", "get_llm", "langchain_groq"]
        for target in disallowed:
            assert target not in eb.__dict__, f"ExecutionBoundary violates provider independence: contains {target}"
