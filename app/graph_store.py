"""
Persists the in-memory document_graph that doc_mode.py builds during
process_document() to disk, so a separate OS process -- specifically
app/ark_mcp_server.py, which MUST run as its own process under MCP's
stdio transport -- can read the same graph without sharing a live
Python object with the process that built it.

Same gitignored vector_store/ convention as retriever.py's pickled
FAISS/BM25 state and memory_store.py's session/fact JSON stores. Uses
networkx's built-in node_link_data/node_link_graph (JSON-serializable,
round-trips node and edge attributes -- including the "type"/"category"
fields knowledge_graph.py's citation edges carry) instead of pickle, so
the file is plain, inspectable JSON.

The store path is overridable via the ARK_GRAPH_STORE_PATH environment
variable, read once at import time, so a separate process (like the
MCP server subprocess in tests) can be pointed at an isolated location
without touching the real project's vector_store/.
"""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # Only for static type-checking of the "-> nx.Graph" annotations below
    # (deferred to strings by `from __future__ import annotations`); the
    # real import is local to each function -- see the module-level note
    # in app/knowledge_graph.py for why (this file is on the same eager
    # doc_mode.py -> graph_store.py import chain, so a top-level import
    # here would silently defeat that lazy-loading work).
    import networkx as nx

GRAPH_STORE_PATH = os.environ.get("ARK_GRAPH_STORE_PATH", os.path.join("vector_store", "knowledge_graph.json"))


def save_graph(graph: nx.Graph) -> None:
    """Persists a networkx graph to disk as JSON. No-op if graph is None."""
    if graph is None:
        return
    import networkx as nx

    data = nx.node_link_data(graph, edges="edges")
    os.makedirs(os.path.dirname(GRAPH_STORE_PATH) or ".", exist_ok=True)
    with open(GRAPH_STORE_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def load_graph() -> nx.Graph:
    """
    Loads the persisted graph. Returns an empty nx.Graph() if nothing has
    been persisted yet or the file is corrupt -- never raises, and never
    returns None (knowledge_graph.py's stats functions expect a real
    Graph object).
    """
    import networkx as nx

    if not os.path.exists(GRAPH_STORE_PATH):
        return nx.Graph()
    try:
        with open(GRAPH_STORE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return nx.node_link_graph(data, edges="edges")
    except (json.JSONDecodeError, OSError, ValueError, KeyError):
        return nx.Graph()
