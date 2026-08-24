"""
Integration smoke test: a real MCP client connection to the official
filesystem MCP server, launched via a real `npx` subprocess. No mocking.

Run with: pytest --run-integration tests/test_integration_mcp.py
"""

import asyncio
import shutil
import subprocess

import pytest

from app.mcp_client import (
    SANDBOX_DIR,
    ensure_sandbox_dir,
    connect_filesystem_server,
    list_available_tools,
    call_tool,
    close_connection,
)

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


def test_mcp_filesystem_server_real_connection_and_tool_listing():
    if not _npx_available():
        pytest.skip("npx/Node.js not found on PATH -- MCP filesystem server can't be launched. See SETUP.md.")

    async def run():
        allowed_dir = ensure_sandbox_dir(SANDBOX_DIR)

        connection = await connect_filesystem_server(allowed_dir)
        assert connection["success"], f"Failed to connect to the real MCP server: {connection.get('error')}"

        try:
            session = connection["session"]

            tools_result = await list_available_tools(session)
            assert tools_result["success"], tools_result.get("error")

            tool_names = {t["name"] for t in tools_result["tools"]}
            # The real count from the official server is well into double
            # digits; not hard-coding the exact number since it can grow
            # with server updates, but a trivial/empty list would mean
            # something is badly wrong (e.g. a mock slipped in).
            assert len(tool_names) >= 8, f"Unexpectedly few tools returned: {tool_names}"
            assert "list_directory" in tool_names
            assert "read_file" in tool_names

            listing = await call_tool(session, "list_directory", {"path": allowed_dir})
            assert listing["success"], listing.get("error")
            assert listing["text"].strip() != ""
            assert "welcome.txt" in listing["text"]
        finally:
            await close_connection(connection)

    asyncio.run(run())
