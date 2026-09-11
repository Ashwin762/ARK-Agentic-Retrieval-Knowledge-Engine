"""
End-to-end proof that ARK Knowledge Graph MCP Server (app/ark_mcp_server.py)
actually speaks the real MCP protocol: spawns it as a real subprocess
over stdio (`python -m app.ark_mcp_server`), connects using the SAME
generic session helpers app/mcp_client.py already uses for the official
filesystem MCP server (list_available_tools, call_tool -- those two are
server-agnostic; only connect_filesystem_server() is filesystem-specific),
lists its tools, calls several of them against a real small test graph,
and checks real results come back.

Marked @pytest.mark.integration since it spawns a real subprocess --
skipped by default, run with `pytest --run-integration` or
`pytest -m integration` (see conftest.py / tests/README.md). No LLM
calls happen here: none of the 5 tools under test touch the network --
they only read a persisted graph and call knowledge_graph.py's pure
stats/lookup functions.
"""

import asyncio
import os
import sys
from contextlib import AsyncExitStack

import networkx as nx
import pytest

from mcp import ClientSession
from mcp.client.stdio import stdio_client, StdioServerParameters

from app.mcp_client import list_available_tools, call_tool
from app import graph_store

pytestmark = pytest.mark.integration

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _build_test_graph() -> nx.Graph:
    """
    A small, real graph shaped like what build_graph()/build_citation_graph()
    actually produce (general entity relations plus citation/authorship
    edges with "type"/"category" attrs) -- built directly with networkx,
    no LLM calls, so this test is fast and free.
    """
    g = nx.Graph()
    g.add_node("ARK")
    g.add_node("Retrieval-Augmented Generation")
    g.add_node("Ada Lovelace")
    g.add_node("Alan Turing")

    g.add_edge("ARK", "Retrieval-Augmented Generation", type="uses")
    g.add_edge("ARK", "Ada Lovelace",
               source="ARK", target="Ada Lovelace", type="authored-by", category="citation")
    g.add_edge("ARK", "Alan Turing",
               source="ARK", target="Alan Turing", type="cites", category="citation")
    return g


async def _connect_ark_mcp_server(env: dict) -> dict:
    """
    Launches app/ark_mcp_server.py as a real subprocess
    (`<this interpreter> -m app.ark_mcp_server`, cwd=repo root) and
    establishes a live MCP ClientSession over its stdio -- the same
    stdio_client/ClientSession primitives app.mcp_client.connect_filesystem_server
    uses, just parameterized for this server instead of the official
    filesystem one.
    """
    exit_stack = AsyncExitStack()
    try:
        server_params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "app.ark_mcp_server"],
            cwd=REPO_ROOT,
            env=env,
        )
        read, write = await exit_stack.enter_async_context(stdio_client(server_params))
        session = await exit_stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
        return {"success": True, "session": session, "_exit_stack": exit_stack}
    except Exception as e:
        await exit_stack.aclose()
        return {"success": False, "error": f"{type(e).__name__}: {e}"}


def test_ark_mcp_server_end_to_end(tmp_path, monkeypatch):
    # Persist a real small test graph to an isolated path, and point the
    # about-to-be-spawned subprocess at that same path via env var --
    # never touches the project's real vector_store/knowledge_graph.json.
    store_path = str(tmp_path / "test_knowledge_graph.json")
    monkeypatch.setattr(graph_store, "GRAPH_STORE_PATH", store_path)
    graph_store.save_graph(_build_test_graph())
    assert os.path.exists(store_path), "test setup: graph fixture failed to write"

    subprocess_env = {"ARK_GRAPH_STORE_PATH": store_path}

    async def run():
        connection = await _connect_ark_mcp_server(subprocess_env)
        assert connection["success"], f"Failed to connect to ark_mcp_server: {connection.get('error')}"

        try:
            session = connection["session"]

            # ── list_tools: all 5 tools are really registered ──────────
            tools_result = await list_available_tools(session)
            assert tools_result["success"], tools_result.get("error")
            tool_names = {t["name"] for t in tools_result["tools"]}
            assert tool_names == {
                "list_entities", "get_entity_neighbors", "search_entities",
                "get_citation_stats", "get_graph_summary",
            }

            # ── get_graph_summary: real node/edge counts from the real graph ──
            summary = await call_tool(session, "get_graph_summary", {})
            assert summary["success"], summary.get("error")
            assert '"node_count": 4' in summary["text"]
            assert '"edge_count": 3' in summary["text"]

            # ── list_entities: the exact 4 nodes we wrote ───────────────
            listed = await call_tool(session, "list_entities", {})
            assert listed["success"], listed.get("error")
            for name in ["ARK", "Retrieval-Augmented Generation", "Ada Lovelace", "Alan Turing"]:
                assert name in listed["text"]

            # ── get_entity_neighbors: real neighbor lookup for "ARK" ────
            neighbors = await call_tool(session, "get_entity_neighbors", {"entity_name": "ARK", "top_k": 5})
            assert neighbors["success"], neighbors.get("error")
            assert '"found": true' in neighbors["text"]
            assert "Ada Lovelace" in neighbors["text"]
            assert "Alan Turing" in neighbors["text"]

            # ── get_entity_neighbors: unknown entity comes back cleanly ─
            missing = await call_tool(session, "get_entity_neighbors", {"entity_name": "Nobody"})
            assert missing["success"], missing.get("error")
            assert '"found": false' in missing["text"]

            # ── search_entities: substring match ────────────────────────
            search = await call_tool(session, "search_entities", {"query": "lovelace"})
            assert search["success"], search.get("error")
            assert "Ada Lovelace" in search["text"]
            assert "Alan Turing" not in search["text"]

            # ── get_citation_stats: real citation/authorship counts ─────
            citation = await call_tool(session, "get_citation_stats", {})
            assert citation["success"], citation.get("error")
            assert '"total_citation_edges": 2' in citation["text"]
            assert "Ada Lovelace" in citation["text"]  # top_authors
            assert "Alan Turing" in citation["text"]   # top_cited
        finally:
            exit_stack = connection.get("_exit_stack")
            if exit_stack is not None:
                await exit_stack.aclose()

    asyncio.run(run())
