"""
Real MCP client integration — connects ARK to the official
@modelcontextprotocol/server-filesystem MCP server (run via npx) over stdio,
using the official `mcp` Python SDK. No mocking: this spawns a real
subprocess and speaks the real MCP protocol to it.

Isolated from the rest of ARK: nothing here is imported by retriever.py,
evaluator.py, doc_mode.py, or knowledge_graph.py, and nothing in those
files is imported here.
"""

import os
from contextlib import AsyncExitStack

from mcp import ClientSession
from mcp.client.stdio import stdio_client, StdioServerParameters

SANDBOX_DIR = os.path.abspath("./mcp_sandbox")
SANDBOX_SAMPLE_FILE = os.path.join(SANDBOX_DIR, "welcome.txt")


def ensure_sandbox_dir(allowed_dir: str = SANDBOX_DIR) -> str:
    """
    Creates the sandbox directory (and a sample .txt file) if they don't
    already exist. This directory is the ONLY path the filesystem MCP
    server is ever launched against — it cannot see anything outside it.
    """
    os.makedirs(allowed_dir, exist_ok=True)
    sample_path = os.path.join(allowed_dir, "welcome.txt")
    if not os.path.exists(sample_path):
        with open(sample_path, "w", encoding="utf-8") as f:
            f.write(
                "This is a sample file inside ARK's MCP sandbox.\n"
                "It exists so the filesystem MCP server has something\n"
                "real to list and read when ARK connects to it.\n"
            )
    return allowed_dir


async def connect_filesystem_server(allowed_dir: str) -> dict:
    """
    Launches the official filesystem MCP server as a subprocess
    (`npx -y @modelcontextprotocol/server-filesystem <allowed_dir>`) and
    establishes a live MCP ClientSession over its stdio.

    Returns on success:
        {"success": True, "session": ClientSession, "_exit_stack": AsyncExitStack}
    Returns on failure (npx missing, server failed to start, handshake
    failed, etc.):
        {"success": False, "error": "<clear message>"}

    The caller is responsible for calling close_connection() on the
    returned connection once done, to shut the subprocess down cleanly.
    """
    exit_stack = AsyncExitStack()
    try:
        server_params = StdioServerParameters(
            command="npx",
            args=["-y", "@modelcontextprotocol/server-filesystem", allowed_dir],
        )
        read, write = await exit_stack.enter_async_context(stdio_client(server_params))
        session = await exit_stack.enter_async_context(ClientSession(read, write))
        await session.initialize()

        return {"success": True, "session": session, "_exit_stack": exit_stack}

    except FileNotFoundError as e:
        await exit_stack.aclose()
        return {"success": False, "error": f"npx not found on this machine — is Node.js installed and on PATH? ({e})"}
    except Exception as e:
        await exit_stack.aclose()
        return {"success": False, "error": f"Failed to start/connect to the filesystem MCP server: {type(e).__name__}: {e}"}


async def close_connection(connection: dict) -> None:
    """Gracefully tears down a connection returned by connect_filesystem_server()."""
    exit_stack = connection.get("_exit_stack")
    if exit_stack is not None:
        try:
            await exit_stack.aclose()
        except Exception as e:
            print(f"[mcp_client] Error while closing MCP connection (non-fatal): {e}")


async def list_available_tools(session: ClientSession) -> dict:
    """
    Queries the connected MCP server for the tools it exposes.

    Returns {"success": True, "tools": [{"name", "description"}, ...]}
    or {"success": False, "error": "..."} — never raises.
    """
    try:
        result = await session.list_tools()
        tools = [{"name": t.name, "description": t.description or ""} for t in result.tools]
        return {"success": True, "tools": tools}
    except Exception as e:
        return {"success": False, "error": f"Failed to list MCP tools: {type(e).__name__}: {e}"}


async def call_tool(session: ClientSession, tool_name: str, arguments: dict) -> dict:
    """
    Invokes a tool on the connected MCP server and returns its result.

    Returns {"success": True, "text": "<concatenated text content>", "raw": CallToolResult}
    or {"success": False, "error": "..."} — never raises.
    """
    try:
        result = await session.call_tool(tool_name, arguments)
        text_parts = [block.text for block in result.content if getattr(block, "type", None) == "text"]
        text = "\n".join(text_parts)

        if result.isError:
            return {"success": False, "error": text or f"Tool '{tool_name}' reported an error"}

        return {"success": True, "text": text, "raw": result}
    except Exception as e:
        return {"success": False, "error": f"Failed to call tool '{tool_name}': {type(e).__name__}: {e}"}


async def run_filesystem_demo(allowed_dir: str = None) -> dict:
    """
    End-to-end demo used by the UI: connects to the real filesystem MCP
    server scoped to `allowed_dir`, lists the server's tools, calls
    "list_directory" on it, and cleanly disconnects.

    `allowed_dir` defaults to the built-in SANDBOX_DIR when omitted/blank —
    same as before, and it's auto-created (with its sample file) if
    missing. Any other directory is treated as user-supplied and must
    already exist as a real directory; it is validated but never
    auto-created, since it can be an arbitrary local path.

    Always returns a dict with "success" plus either the results or a
    clear "error" message — this function is designed to never raise,
    so it's safe to call directly from a Streamlit button handler.
    """
    allowed_dir = (allowed_dir or SANDBOX_DIR).strip()

    if os.path.abspath(allowed_dir) == SANDBOX_DIR:
        allowed_dir = ensure_sandbox_dir(SANDBOX_DIR)
    elif not os.path.isdir(allowed_dir):
        return {
            "success": False,
            "error": f"'{allowed_dir}' does not exist or is not a directory.",
            "allowed_dir": allowed_dir,
        }

    connection = await connect_filesystem_server(allowed_dir)
    if not connection["success"]:
        return {"success": False, "error": connection["error"], "allowed_dir": allowed_dir}

    try:
        session = connection["session"]

        tools_result = await list_available_tools(session)
        if not tools_result["success"]:
            return {"success": False, "error": tools_result["error"], "allowed_dir": allowed_dir}

        listing_result = await call_tool(session, "list_directory", {"path": allowed_dir})
        if not listing_result["success"]:
            return {
                "success": False,
                "error": listing_result["error"],
                "allowed_dir": allowed_dir,
                "tools": tools_result["tools"],
            }

        return {
            "success": True,
            "allowed_dir": allowed_dir,
            "tools": tools_result["tools"],
            "listing": listing_result["text"],
        }
    finally:
        await close_connection(connection)
