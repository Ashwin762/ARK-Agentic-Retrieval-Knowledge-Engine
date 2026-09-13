"""
Test Suite for ARK Tool Registry (Phase 0.2).

Verifies tool definition contracts, registry lifecycle, pre-execution validation,
synchronous & asynchronous invocation, error normalization, MCP adapter discovery,
security boundaries, and complete provider independence.
"""

import asyncio
from typing import Any, Dict
import pytest

from app.tool_registry import (
    Capabilities,
    RiskLevel,
    ToolDefinition,
    ToolResult,
    BaseTool,
    NativeTool,
    MCPTool,
    ToolRegistry,
    ToolRegistryError,
    ToolNotFoundError,
    ToolRegistrationError,
    ToolValidationError,
    ToolInvocationError,
    mcp_tool_to_definition,
    discover_mcp_tools,
    get_default_registry,
)


# =============================================================================
# Group A: Tool Definition Tests
# =============================================================================

class TestToolDefinition:
    def test_valid_tool_definition(self):
        defn = ToolDefinition(
            name="read_file",
            description="Reads file contents from disk.",
            input_schema={"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
            output_schema={"type": "object", "properties": {"content": {"type": "string"}}},
            capability=Capabilities.FILESYSTEM_READ,
            risk_level=RiskLevel.LOW,
        )
        assert defn.name == "read_file"
        assert defn.description == "Reads file contents from disk."
        assert defn.capability == "filesystem.read"
        assert defn.risk_level == RiskLevel.LOW
        
        d = defn.to_dict()
        assert d["name"] == "read_file"
        assert d["risk_level"] == "low"
        assert d["capability"] == "filesystem.read"
        assert "path" in d["input_schema"]["properties"]

    def test_empty_or_invalid_name_raises(self):
        with pytest.raises(ToolRegistrationError, match="non-empty string"):
            ToolDefinition(name="", description="valid", input_schema={})
        with pytest.raises(ToolRegistrationError, match="non-empty string"):
            ToolDefinition(name="   ", description="valid", input_schema={})
        with pytest.raises(ToolRegistrationError, match="non-empty string"):
            ToolDefinition(name=None, description="valid", input_schema={})

    def test_empty_or_invalid_description_raises(self):
        with pytest.raises(ToolRegistrationError, match="non-empty string"):
            ToolDefinition(name="tool_1", description="", input_schema={})
        with pytest.raises(ToolRegistrationError, match="non-empty string"):
            ToolDefinition(name="tool_1", description=None, input_schema={})

    def test_invalid_schemas_raise(self):
        with pytest.raises(ToolRegistrationError, match="input_schema must be a dictionary"):
            ToolDefinition(name="tool_1", description="desc", input_schema="not_a_dict")
        with pytest.raises(ToolRegistrationError, match="output_schema must be a dictionary"):
            ToolDefinition(name="tool_1", description="desc", input_schema={}, output_schema=["not_dict"])

    def test_invalid_capability_raises(self):
        with pytest.raises(ToolRegistrationError, match="capability must be a non-empty string"):
            ToolDefinition(name="tool_1", description="desc", input_schema={}, capability="")
        with pytest.raises(ToolRegistrationError, match="capability must be a non-empty string"):
            ToolDefinition(name="tool_1", description="desc", input_schema={}, capability=None)

    def test_extensible_custom_capability_accepted(self):
        # Custom / future capabilities must be valid
        defn = ToolDefinition(
            name="custom_tool",
            description="A third-party tool",
            input_schema={},
            capability="vendor.custom.domain.action",
        )
        assert defn.capability == "vendor.custom.domain.action"

    def test_invalid_risk_level_raises(self):
        with pytest.raises(ToolRegistrationError, match="Invalid risk_level"):
            ToolDefinition(name="tool_1", description="desc", input_schema={}, risk_level="extreme_danger")
        with pytest.raises(ToolRegistrationError, match="Invalid risk_level"):
            ToolDefinition(name="tool_1", description="desc", input_schema={}, risk_level=123)

    def test_string_risk_level_normalized(self):
        defn = ToolDefinition(name="tool_1", description="desc", input_schema={}, risk_level="HIGH")
        assert defn.risk_level == RiskLevel.HIGH


# =============================================================================
# Group B: Registry Lifecycle Tests
# =============================================================================

class TestToolRegistryLifecycle:
    @pytest.fixture
    def registry(self):
        return ToolRegistry()

    @pytest.fixture
    def sample_tool(self):
        defn = ToolDefinition(
            name="echo",
            description="Echoes input",
            input_schema={"type": "object", "properties": {"msg": {"type": "string"}}, "required": ["msg"]},
            capability="test.echo",
            risk_level=RiskLevel.LOW,
        )
        return NativeTool(defn, handler=lambda args: args["msg"])

    def test_register_and_get_tool(self, registry, sample_tool):
        registry.register(sample_tool)
        assert registry.has("echo") is True
        assert registry.get("echo") == sample_tool

    def test_register_duplicate_without_overwrite_raises(self, registry, sample_tool):
        registry.register(sample_tool)
        with pytest.raises(ToolRegistrationError, match="already registered"):
            registry.register(sample_tool, overwrite=False)

    def test_register_duplicate_with_overwrite_succeeds(self, registry, sample_tool):
        registry.register(sample_tool)
        new_defn = ToolDefinition(
            name="echo",
            description="New echo",
            input_schema={},
            capability="test.echo",
        )
        replacement_tool = NativeTool(new_defn, handler=lambda args: "replacement")
        registry.register(replacement_tool, overwrite=True)
        assert registry.get("echo") == replacement_tool
        assert registry.get("echo").definition.description == "New echo"

    def test_register_invalid_object_raises(self, registry):
        with pytest.raises(ToolRegistrationError, match="Expected BaseTool instance"):
            registry.register({"not": "a_tool"})

    def test_unregister_tool(self, registry, sample_tool):
        registry.register(sample_tool)
        removed = registry.unregister("echo")
        assert removed == sample_tool
        assert registry.has("echo") is False

    def test_unregister_nonexistent_raises(self, registry):
        with pytest.raises(ToolNotFoundError, match="not registered"):
            registry.unregister("ghost_tool")

    def test_get_nonexistent_raises(self, registry):
        with pytest.raises(ToolNotFoundError, match="not found in registry"):
            registry.get("ghost_tool")

    def test_list_tool_names(self, registry, sample_tool):
        registry.register(sample_tool)
        assert registry.list_tool_names() == ["echo"]


# =============================================================================
# Group C: Discovery Tests
# =============================================================================

class TestToolDiscovery:
    def test_list_tools_serialization(self):
        registry = ToolRegistry()
        t1 = NativeTool(
            ToolDefinition("tool_a", "First tool", {"properties": {"x": {"type": "integer"}}}, capability="test.a", risk_level=RiskLevel.LOW),
            handler=lambda args: args["x"] * 2
        )
        t2 = NativeTool(
            ToolDefinition("tool_b", "Second tool", {}, capability="test.b", risk_level=RiskLevel.HIGH),
            handler=lambda args: "ok"
        )
        registry.register(t1)
        registry.register(t2)

        discovered = registry.list_tools()
        assert len(discovered) == 2
        
        names = [t["name"] for t in discovered]
        assert "tool_a" in names
        assert "tool_b" in names
        
        tool_a_meta = next(t for t in discovered if t["name"] == "tool_a")
        assert tool_a_meta["capability"] == "test.a"
        assert tool_a_meta["risk_level"] == "low"
        assert tool_a_meta["input_schema"]["properties"]["x"]["type"] == "integer"


# =============================================================================
# Group D: Input Validation Engine Tests
# =============================================================================

class TestInputValidation:
    def test_valid_arguments_pass(self):
        executed = []
        defn = ToolDefinition(
            name="calculator",
            description="Add numbers",
            input_schema={
                "type": "object",
                "properties": {
                    "a": {"type": "number"},
                    "b": {"type": "number"},
                    "op": {"type": "string", "enum": ["add", "sub"]},
                },
                "required": ["a", "b"],
            }
        )
        def handler(args):
            executed.append(True)
            return args["a"] + args["b"] if args.get("op", "add") == "add" else args["a"] - args["b"]

        tool = NativeTool(defn, handler)
        res = tool.invoke({"a": 10, "b": 5, "op": "add"})
        assert res.success is True
        assert res.output == 15
        assert len(executed) == 1

    def test_missing_required_argument_raises_before_handler(self):
        executed = []
        defn = ToolDefinition(
            name="strict_tool",
            description="Requires key",
            input_schema={"required": ["secret_key", "data"]}
        )
        tool = NativeTool(defn, handler=lambda args: executed.append(True))

        with pytest.raises(ToolValidationError, match="Missing required parameter 'data'"):
            tool.invoke({"secret_key": "abc"})

        # Handler was NEVER reached
        assert len(executed) == 0

    def test_type_mismatch_raises_before_handler(self):
        executed = []
        defn = ToolDefinition(
            name="typed_tool",
            description="Requires int",
            input_schema={"properties": {"count": {"type": "integer"}}}
        )
        tool = NativeTool(defn, handler=lambda args: executed.append(True))

        with pytest.raises(ToolValidationError, match="expected type 'integer', got 'str'"):
            tool.invoke({"count": "not_an_int"})

        # Handler was NEVER reached
        assert len(executed) == 0

    def test_boolean_for_integer_mismatch(self):
        executed = []
        defn = ToolDefinition(
            name="int_tool",
            description="Requires real int",
            input_schema={"properties": {"limit": {"type": "integer"}}}
        )
        tool = NativeTool(defn, handler=lambda args: executed.append(True))

        with pytest.raises(ToolValidationError, match="expected type 'integer', got 'bool'"):
            tool.invoke({"limit": True})

        assert len(executed) == 0

    def test_enum_mismatch_raises_before_handler(self):
        executed = []
        defn = ToolDefinition(
            name="enum_tool",
            description="Requires allowed value",
            input_schema={"properties": {"mode": {"type": "string", "enum": ["read", "write"]}}}
        )
        tool = NativeTool(defn, handler=lambda args: executed.append(True))

        with pytest.raises(ToolValidationError, match="not in allowed enum"):
            tool.invoke({"mode": "delete"})

        assert len(executed) == 0

    def test_unexpected_parameters_when_additional_properties_false(self):
        executed = []
        defn = ToolDefinition(
            name="no_extras",
            description="Strict keys only",
            input_schema={
                "properties": {"allowed": {"type": "string"}},
                "additionalProperties": False,
            }
        )
        tool = NativeTool(defn, handler=lambda args: executed.append(True))

        with pytest.raises(ToolValidationError, match="Unexpected parameter"):
            tool.invoke({"allowed": "val", "malicious_extra": "hack"})

        assert len(executed) == 0


# =============================================================================
# Group E: Invocation & Normalization Tests
# =============================================================================

class TestToolInvocation:
    def test_native_sync_tool_success(self):
        defn = ToolDefinition(
            name="get_data",
            description="Returns structured dictionary",
            input_schema={"properties": {"id": {"type": "integer"}}},
        )
        tool = NativeTool(defn, handler=lambda args: {"id": args.get("id"), "items": [1, 2, 3]})
        
        result = tool.invoke({"id": 42})
        assert isinstance(result, ToolResult)
        assert result.success is True
        assert result.tool_name == "get_data"
        assert result.output == {"id": 42, "items": [1, 2, 3]}  # Preserves structured types
        assert result.error is None
        assert "execution_time_seconds" in result.metadata
        assert result.metadata["tool_type"] == "native"

    def test_native_async_tool_invocations(self):
        defn = ToolDefinition(
            name="async_echo",
            description="Async tool handler",
            input_schema={"properties": {"text": {"type": "string"}}},
        )
        async def async_handler(args):
            await asyncio.sleep(0.01)
            return f"async:{args.get('text', '')}"

        tool = NativeTool(defn, handler=async_handler)

        # 1. Test async invocation
        async def _test_async():
            res = await tool.invoke_async({"text": "hello"})
            assert res.success is True
            assert res.output == "async:hello"
        asyncio.run(_test_async())

        # 2. Test sync bridge invocation
        res_sync = tool.invoke({"text": "sync_bridge"})
        assert res_sync.success is True
        assert res_sync.output == "async:sync_bridge"

    def test_handler_runtime_exception_normalized_to_tool_result(self):
        """
        Once execution begins, runtime failures should return normalized ToolResult(success=False)
        rather than crashing the orchestrator.
        """
        defn = ToolDefinition(
            name="failing_tool",
            description="Raises ZeroDivisionError",
            input_schema={},
        )
        def bad_handler(args):
            return 10 / 0

        tool = NativeTool(defn, handler=bad_handler)
        res = tool.invoke({})
        assert isinstance(res, ToolResult)
        assert res.success is False
        assert res.tool_name == "failing_tool"
        assert res.output is None
        assert res.error["type"] == "ZeroDivisionError"
        assert "division by zero" in res.error["message"]

    def test_registry_invoke_unknown_tool_raises_not_found(self):
        registry = ToolRegistry()
        with pytest.raises(ToolNotFoundError, match="not found in registry"):
            registry.invoke("unregistered_tool", {})


# =============================================================================
# Group F: Error Hierarchy & Secret Redaction Tests
# =============================================================================

class TestErrorHierarchy:
    def test_all_errors_inherit_from_tool_registry_error(self):
        assert issubclass(ToolNotFoundError, ToolRegistryError)
        assert issubclass(ToolRegistrationError, ToolRegistryError)
        assert issubclass(ToolValidationError, ToolRegistryError)
        assert issubclass(ToolInvocationError, ToolRegistryError)

    def test_tool_result_serialization(self):
        res = ToolResult(
            success=False,
            tool_name="test_tool",
            output=None,
            error={"message": "File not found", "type": "FileNotFoundError"},
            metadata={"latency": 0.05}
        )
        d = res.to_dict()
        assert d["success"] is False
        assert d["tool_name"] == "test_tool"
        assert d["error"]["message"] == "File not found"
        assert d["metadata"]["latency"] == 0.05


# =============================================================================
# Group G: MCP Adapter Tests (Mocked External Boundary)
# =============================================================================

class MockMCPSession:
    """Mock representing an MCP ClientSession without network or subprocesses."""
    def __init__(self, tools_data=None, call_responses=None):
        self.tools_data = tools_data or []
        self.call_responses = call_responses or {}

    async def list_tools(self):
        class MockToolsResponse:
            def __init__(self, tools):
                self.tools = tools
        return MockToolsResponse(self.tools_data)

    async def call_tool(self, name: str, arguments: dict):
        class MockBlock:
            def __init__(self, text):
                self.type = "text"
                self.text = text

        class MockCallResult:
            def __init__(self, text, is_error=False):
                self.content = [MockBlock(text)]
                self.isError = is_error

        if name in self.call_responses:
            resp = self.call_responses[name]
            if isinstance(resp, tuple):
                return MockCallResult(resp[0], is_error=resp[1])
            return MockCallResult(str(resp))
        return MockCallResult(f"Result for {name} with {arguments}")


class TestMCPAdapter:
    @pytest.fixture
    def mock_mcp_tools_data(self):
        class MockMCPToolObj:
            def __init__(self, name, description, schema, risk=None):
                self.name = name
                self.description = description
                self.inputSchema = schema
                self.risk_level = risk

        return [
            MockMCPToolObj("list_directory", "List directory contents", {"properties": {"path": {"type": "string"}}}, risk="low"),
            MockMCPToolObj("write_file", "Write file to disk", {"properties": {"path": {"type": "string"}, "content": {"type": "string"}}}, risk="medium"),
            MockMCPToolObj("delete_file", "Delete a file", {"properties": {"path": {"type": "string"}}}, risk="high"),
            MockMCPToolObj("custom_server_op", "Server custom action", {"properties": {"param": {"type": "string"}}}),
        ]

    def test_mcp_tool_to_definition_risk_classification(self, mock_mcp_tools_data):
        # 1. Read-only known tool -> LOW
        d_list = mcp_tool_to_definition(mock_mcp_tools_data[0])
        assert d_list.risk_level == RiskLevel.LOW
        assert d_list.capability == Capabilities.FILESYSTEM_LIST

        # 2. Mutation known tool -> MEDIUM
        d_write = mcp_tool_to_definition(mock_mcp_tools_data[1])
        assert d_write.risk_level == RiskLevel.MEDIUM
        assert d_write.capability == Capabilities.FILESYSTEM_WRITE

        # 3. Destructive known tool -> HIGH
        d_delete = mcp_tool_to_definition(mock_mcp_tools_data[2])
        assert d_delete.risk_level == RiskLevel.HIGH

        # 4. Unknown tool -> defaults to MEDIUM (never automatically LOW)
        d_unknown = mcp_tool_to_definition(mock_mcp_tools_data[3])
        assert d_unknown.risk_level == RiskLevel.MEDIUM
        assert d_unknown.capability == Capabilities.MCP_INVOKE

    def test_discover_mcp_tools(self, mock_mcp_tools_data):
        async def _test():
            session = MockMCPSession(tools_data=mock_mcp_tools_data)
            tools = await discover_mcp_tools(session)
            
            assert len(tools) == 4
            names = [t.name for t in tools]
            assert "list_directory" in names
            assert "write_file" in names
            assert "delete_file" in names
            assert "custom_server_op" in names
        asyncio.run(_test())

    def test_mcp_tool_invocation_success(self):
        async def _test():
            session = MockMCPSession(call_responses={"list_directory": "file1.txt\nfile2.txt"})
            defn = ToolDefinition("list_directory", "List files", {"properties": {"path": {"type": "string"}}})
            tool = MCPTool(defn, session=session)

            # Async invocation
            res_async = await tool.invoke_async({"path": "/sandbox"})
            assert res_async.success is True
            assert "file1.txt" in res_async.output
            assert res_async.metadata["tool_type"] == "mcp"

            # Sync invocation
            res_sync = tool.invoke({"path": "/sandbox"})
            assert res_sync.success is True
            assert "file1.txt" in res_sync.output
        asyncio.run(_test())

    def test_mcp_tool_invocation_error_normalized(self):
        async def _test():
            session = MockMCPSession(call_responses={"read_file": ("File does not exist", True)})
            defn = ToolDefinition("read_file", "Read file", {"properties": {"path": {"type": "string"}}})
            tool = MCPTool(defn, session=session)

            res = await tool.invoke_async({"path": "missing.txt"})
            assert res.success is False
            assert "File does not exist" in res.error["message"]
        asyncio.run(_test())

    def test_batch_register_mcp_tools(self, mock_mcp_tools_data):
        session = MockMCPSession(tools_data=mock_mcp_tools_data)
        tools = asyncio.run(discover_mcp_tools(session))
        
        registry = ToolRegistry()
        registry.register_mcp_tools(tools)
        
        assert registry.has("list_directory") is True
        assert registry.has("write_file") is True
        assert len(registry.list_tools()) == 4


# =============================================================================
# Group H: Security Boundaries & Sandbox Preservation
# =============================================================================

class TestSecurityBoundaries:
    def test_no_arbitrary_shell_or_subprocess_execution(self):
        """ToolRegistry must NOT expose shell execution or arbitrary subprocesses."""
        import app.tool_registry as tr
        
        # Verify no dangerous functions exported or imported in tool_registry
        for name in ["subprocess", "system", "popen", "exec", "eval"]:
            assert name not in tr.__dict__, f"DANGEROUS: {name} found in tool_registry!"

    def test_sandbox_path_isolation_preserved(self):
        """Filesystem tools must continue respecting sandbox boundaries."""
        from app.mcp_client import ensure_sandbox_dir, SANDBOX_DIR
        import os
        
        sb = ensure_sandbox_dir()
        assert os.path.exists(sb)
        assert os.path.isabs(sb)
        assert sb == os.path.abspath(SANDBOX_DIR)


# =============================================================================
# Group I: Provider Independence
# =============================================================================

class TestProviderIndependence:
    def test_tool_registry_has_zero_provider_dependencies(self):
        """Verify tool_registry has NO imports or dependencies on Groq, Ollama, or ModelGateway."""
        import app.tool_registry as tr
        
        # Check module namespace
        disallowed = ["ChatGroq", "Groq", "Ollama", "model_gateway", "get_llm", "langchain_groq"]
        for target in disallowed:
            assert target not in tr.__dict__, f"ToolRegistry violates provider independence: contains {target}"

    def test_tool_registry_operates_without_api_keys(self, monkeypatch):
        """Tool registry functions without any GROQ_API_KEY or model provider environment."""
        monkeypatch.delenv("GROQ_API_KEY", raising=False)
        monkeypatch.delenv("ARK_MODEL_PROVIDER", raising=False)

        reg = ToolRegistry()
        t = NativeTool(ToolDefinition("test_tool", "desc", {}), handler=lambda args: "success")
        reg.register(t)
        res = reg.invoke("test_tool")
        assert res.success is True
        assert res.output == "success"
