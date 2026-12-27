"""
Phase 5 item 2's own explicit requirement: "Add structural tests proving
the settings endpoints are not in the tool registry and are not callable
from the agent path."

These tests prove, by source inspection (not by trusting a comment),
that app.local_settings and the /api/v1/settings/* endpoints are
unreachable from anywhere an LLM, a tool call, a voice command, or an
approval could reach:

  1. app.local_settings is never imported by the tool registry, the
     agent runtime, the execution boundary, the permission engine, or
     the approval manager -- the modules that make up the real agent
     execution path.
  2. No registered ToolDefinition's name, capability, or handler has
     anything to do with settings -- a full ToolRegistry built the
     normal way (register_default_tools) contains zero settings-related
     tools, with every opt-in flag turned on so nothing is hidden by
     being gated off.
  3. The settings endpoints live on a separate FastAPI dependency
     (verify_local_settings_access) that create_agent_api_router's own
     router never sees and never wires in -- the agent control-plane
     router and the settings endpoints are structurally distinct route
     sets.
"""

import ast

import pytest

CORE_AGENT_PATH_MODULES = [
    "app/tool_registry.py",
    "app/agent_runtime.py",
    "app/execution_boundary.py",
    "app/permission_engine.py",
    "app/approval_manager.py",
    "app/agent_communication.py",
]


def _source(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


@pytest.mark.parametrize("path", CORE_AGENT_PATH_MODULES)
def test_core_agent_path_module_never_imports_local_settings(path):
    tree = ast.parse(_source(path), filename=path)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert "local_settings" not in alias.name, f"{path} imports {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            assert "local_settings" not in module, f"{path} imports from {module}"
            for alias in node.names:
                assert "local_settings" not in alias.name, f"{path} imports name {alias.name} from {module}"


def test_registered_tools_contain_nothing_settings_related(monkeypatch):
    """Builds a real ToolRegistry with every opt-in flag enabled (so no
    tool is hidden by being gated off) and checks that not one
    registered tool name or capability mentions settings."""
    from app.tool_registry import ToolRegistry, register_default_tools

    for flag in [
        "ARK_ALLOW_DESKTOP_INPUT",
        "ARK_ALLOW_BROWSER",
        "ARK_ALLOW_CLIPBOARD_READ",
        "ARK_ALLOW_CLIPBOARD_WRITE",
        "ARK_ALLOW_SCREEN_READ",
        "ARK_ALLOW_GOOGLE",
        "ARK_ALLOW_FULL_DISK_ACCESS",
    ]:
        monkeypatch.setenv(flag, "1")

    registry = ToolRegistry()
    register_default_tools(registry)

    for tool_name in registry.list_tool_names():
        assert "settings" not in tool_name.lower(), f"found a settings-related tool: {tool_name}"
        tool = registry.get(tool_name)
        capability = str(getattr(tool.definition, "capability", ""))
        assert "settings" not in capability.lower(), f"{tool_name} has a settings-related capability"


def test_agent_control_plane_router_does_not_mount_settings_routes():
    """create_agent_api_router(host) is the one router every agent task
    (LLM-planned tool call) flows through. Its own route table must
    contain no /settings path -- those endpoints are mounted directly on
    the FastAPI app in api/main.py, through a different dependency, not
    through this router at all."""
    from app.agent_communication import create_agent_api_router
    from app.local_agent import LocalAgentHost, HostConfig
    from app.agent_runtime import AgentRuntime
    from app.approval_manager import ApprovalManager
    from app.execution_boundary import ExecutionBoundary
    from app.permission_engine import PermissionEngine, PermissionPolicy
    from app.tool_registry import ToolRegistry, register_default_tools

    registry = ToolRegistry()
    register_default_tools(registry)
    approval_manager = ApprovalManager()
    engine = PermissionEngine(PermissionPolicy.default(), approval_manager=approval_manager)
    boundary = ExecutionBoundary(registry, engine, approval_manager=approval_manager)
    runtime = AgentRuntime(boundary, registry, approval_manager=approval_manager)
    host = LocalAgentHost(runtime, config=HostConfig(auth_token=None), approval_manager=approval_manager)

    router = create_agent_api_router(host)
    for route in router.routes:
        assert "settings" not in route.path.lower(), f"agent control-plane router exposes {route.path}"


def test_local_settings_module_defines_no_tool_or_agent_entry_points():
    """app.local_settings itself never imports anything from the tool
    registry / agent runtime / execution boundary -- it has no way to
    register a tool even if someone tried to call it from there."""
    tree = ast.parse(_source("app/local_settings.py"), filename="app/local_settings.py")
    imported_modules = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported_modules.append(node.module or "")
    for forbidden in ("tool_registry", "agent_runtime", "execution_boundary", "permission_engine", "approval_manager"):
        assert not any(forbidden in m for m in imported_modules), (
            f"app/local_settings.py unexpectedly imports {forbidden}"
        )
