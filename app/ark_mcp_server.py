"""
ARK Knowledge Graph MCP Server -- exposes ARK's existing knowledge graph
(app/knowledge_graph.py) as real MCP tools over stdio, built on the
official `mcp` Python SDK's server API (mcp==1.29.0, the version already
pinned in requirements.txt -- confirmed live: `from mcp.server.fastmcp
import FastMCP` works, and FastMCP exposes the `.tool()` decorator and
`.run(transport="stdio")` used below).

This makes ARK an MCP *provider* as well as a consumer -- see
app/mcp_client.py, which connects ARK TO the official filesystem MCP
server. Any MCP-compliant client (Claude Desktop, another agent, or
ARK's own client code -- see tests/test_ark_mcp_server.py for a real
example using app/mcp_client.py's own connection pattern) can launch
this server as a subprocess and call these tools.

Read-only, and additive: every tool below wraps an existing
app/knowledge_graph.py function UNMODIFIED. This file adds zero new
graph logic beyond get_entity_neighbors' neighbor-ranking, which
duplicates (rather than imports and repurposes) the same sort-by-degree
logic expand_query_with_graph() uses internally, since that function's
own signature/purpose is query-text matching, not single-entity lookup.

── The cross-process graph handoff ─────────────────────────────────
doc_mode.py's document_graph is an in-memory object in the Streamlit
process. MCP's stdio transport requires this server to run as its own
separate OS process, so it cannot share that live object. Instead,
doc_mode.py now persists the graph to disk after building it (see
app/graph_store.py) every time process_document() runs, and every tool
below reloads it fresh from disk on each call -- so this server always
reflects the most recently processed document without needing a
restart, and works correctly even if no document has been processed
yet (load_graph() returns an empty graph rather than erroring).

── Running standalone ──────────────────────────────────────────────
    python -m app.ark_mcp_server

This starts the server and blocks, listening on stdio, until the
client disconnects -- by design, it prints nothing to stdout (stdio IS
the MCP transport; anything written there would corrupt the protocol
stream). FastMCP's own logging goes to stderr instead.

── Connecting Claude Desktop (or any other MCP client) to it ───────
Add this to Claude Desktop's claude_desktop_config.json:

    {
      "mcpServers": {
        "ark-knowledge-graph": {
          "command": "<path-to-this-repo>/venv/Scripts/python.exe",
          "args": ["-m", "app.ark_mcp_server"],
          "cwd": "<path-to-this-repo>"
        }
      }
    }

`cwd` matters: it's how the server finds vector_store/knowledge_graph.json,
the graph doc_mode.py already persisted from a real ARK session. Any
other MCP client that can launch a command + args + cwd over stdio
connects the exact same way -- Claude Desktop is just the most common
one, not a special case.
"""

from mcp.server.fastmcp import FastMCP

from app import knowledge_graph as kg
from app.graph_store import load_graph

mcp = FastMCP(
    "ark-knowledge-graph",
    instructions=(
        "Read-only access to ARK's document knowledge graph -- entities, "
        "relations, and citation/authorship links extracted from the most "
        "recently processed document. Call get_graph_summary() first to see "
        "what's currently loaded."
    ),
)


@mcp.tool()
def list_entities() -> dict:
    """Lists every entity name in the currently loaded knowledge graph."""
    graph = load_graph()
    return {"entities": list(graph.nodes()), "count": graph.number_of_nodes()}


@mcp.tool()
def get_entity_neighbors(entity_name: str, top_k: int = 5) -> dict:
    """
    Returns the top_k neighbors of a given entity, most-connected
    (highest degree) first -- the same neighbor-ranking logic
    expand_query_with_graph() uses internally, applied directly to one
    named entity instead of a free-text query.
    """
    graph = load_graph()
    if not graph.has_node(entity_name):
        return {"entity": entity_name, "found": False, "neighbors": []}

    top_neighbors = sorted(graph.neighbors(entity_name), key=lambda n: graph.degree(n), reverse=True)[:top_k]
    neighbors = []
    for neighbor in top_neighbors:
        edge_data = graph.get_edge_data(entity_name, neighbor) or {}
        neighbors.append({
            "name": neighbor,
            "degree": graph.degree(neighbor),
            "relation_type": edge_data.get("type", "related_to"),
        })
    return {"entity": entity_name, "found": True, "neighbors": neighbors}


@mcp.tool()
def search_entities(query: str) -> dict:
    """Case-insensitive substring search over entity names in the currently loaded graph."""
    graph = load_graph()
    needle = query.strip().lower()
    matches = [n for n in graph.nodes() if needle and needle in str(n).lower()]
    return {"query": query, "matches": matches, "count": len(matches)}


@mcp.tool()
def get_citation_stats() -> dict:
    """
    Citation/authorship summary for the currently loaded graph -- total
    citation edges, counts per relation type, top cited entities, top
    authors. Wraps knowledge_graph.get_citation_stats() unmodified.
    """
    return kg.get_citation_stats(load_graph())


@mcp.tool()
def get_graph_summary() -> dict:
    """
    Overall graph summary -- node count, edge count, and the top 5
    entities by degree. Wraps knowledge_graph.get_graph_stats() unmodified.
    """
    return kg.get_graph_stats(load_graph())


if __name__ == "__main__":
    mcp.run(transport="stdio")
