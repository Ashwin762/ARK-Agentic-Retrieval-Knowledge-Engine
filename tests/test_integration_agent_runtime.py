"""
Real, end-to-end integration test for the Agent Runtime chain:
AgentRuntime -> ExecutionBoundary -> PermissionEngine -> real
list_sandbox_files tool -> app/mcp_client.py -> a real `npx` MCP
filesystem subprocess.

This is the first time this full chain has ever been exercised for
real. No mocking at any layer: real PermissionPolicy.default(), real
ExecutionBoundary, real AgentRuntime (a real Groq LLM call for
planning and for goal verification), the real list_sandbox_files tool
registered via app.tool_registry.register_default_tools(), and a real
MCP filesystem server subprocess.

Marked @pytest.mark.integration: costs a real LLM call and spawns a
real subprocess. Run with `pytest --run-integration` or `-m
integration` (see conftest.py / tests/README.md). Requires Node/npx
on PATH, same as tests/test_integration_mcp.py.
"""

import shutil
import subprocess

import pytest

from app import mcp_client
from app.tool_registry import ToolRegistry, register_default_tools
from app.permission_engine import PermissionEngine, PermissionPolicy, Decision
from app.execution_boundary import ExecutionBoundary
from app.agent_runtime import AgentRuntime, AgentStatus

pytestmark = pytest.mark.integration


def _npx_available() -> bool:
    npx_path = shutil.which("npx") or shutil.which("npx.cmd")
    if not npx_path:
        return False
    try:
        subprocess.run([npx_path, "--version"], capture_output=True, timeout=15)
        return True
    except Exception:
        return False


def test_agent_runtime_lists_sandbox_files_end_to_end_with_real_mcp():
    if not _npx_available():
        pytest.skip("npx/Node.js not found on PATH -- MCP filesystem server can't be launched. See SETUP.md.")

    registry = ToolRegistry()
    register_default_tools(registry)
    assert registry.has("list_sandbox_files"), "the real tool must actually be registered"

    engine = PermissionEngine(PermissionPolicy.default())

    # Spy (not mock) on the real evaluate() -- still runs the actual policy
    # logic every time; this only lets us assert on the decision it made.
    captured_decisions = []
    real_evaluate = engine.evaluate

    def _spy_evaluate(*args, **kwargs):
        decision = real_evaluate(*args, **kwargs)
        captured_decisions.append(decision)
        return decision

    engine.evaluate = _spy_evaluate

    # Spy on the real MCP connection function -- confirms the actual
    # mcp_client.py code path fired (a real subprocess), not a stand-in.
    # The tool handler does `from app.mcp_client import
    # connect_filesystem_server` INSIDE the function body, so it re-resolves
    # this module attribute at call time and will pick up the spy.
    connect_calls = []
    real_connect = mcp_client.connect_filesystem_server

    async def _spy_connect(allowed_dir):
        result = await real_connect(allowed_dir)
        connect_calls.append((allowed_dir, result))
        return result

    mcp_client.connect_filesystem_server = _spy_connect

    try:
        boundary = ExecutionBoundary(registry, engine)
        runtime = AgentRuntime(boundary, registry)  # llm=None -> real model_gateway LLM

        result = runtime.run("List the files in the sandbox directory using the list_sandbox_files tool.")

        # ── The task actually completed, using the real tool ──────────
        assert result.status == AgentStatus.COMPLETED, (
            f"expected COMPLETED, got {result.status.value}: {result.failure_reason}"
        )
        assert result.is_success is True
        assert result.tool_calls_count >= 1

        # ── The permission decision was really ALLOW ───────────────────
        tool_decisions = [d for d in captured_decisions if d.tool_name == "list_sandbox_files"]
        assert tool_decisions, "list_sandbox_files was never evaluated for permission"
        assert all(d.decision == Decision.ALLOW for d in tool_decisions), (
            f"expected ALLOW for every evaluation, got {[d.decision for d in tool_decisions]}"
        )
        assert all(d.risk_level == "low" for d in tool_decisions)
        assert all(d.capability == "filesystem.read" for d in tool_decisions)

        # ── The execution boundary really called the real MCP tool ─────
        assert connect_calls, "connect_filesystem_server was never actually invoked -- nothing real happened"
        allowed_dir, connection_result = connect_calls[0]
        assert connection_result["success"] is True, connection_result.get("error")
        assert allowed_dir == mcp_client.SANDBOX_DIR

        # ── A real file listing came back (not a canned/mocked string) ─
        tool_observations = [o for o in result.observations if o.tool_name == "list_sandbox_files"]
        assert tool_observations, "no observation recorded for list_sandbox_files"
        assert tool_observations[0].success is True
        assert "welcome.txt" in tool_observations[0].output
    finally:
        engine.evaluate = real_evaluate
        mcp_client.connect_filesystem_server = real_connect
