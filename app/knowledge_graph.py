# Deferred evaluation of type hints (e.g. "-> nx.Graph" below) so this
# module doesn't need networkx imported just to be imported itself --
# networkx (and matplotlib, in render_graph_png) are loaded lazily, only
# on first real graph call, regardless of ARK_LOW_MEMORY_MODE (a pure
# win either way: ~20MB/~38MB respectively, never needed unless a graph
# feature is actually used -- see DEPLOYMENT.md for the measurement).
from __future__ import annotations

import json
import os
import tempfile
from typing import TYPE_CHECKING
from langchain_core.messages import HumanMessage
from dotenv import load_dotenv

from app.model_gateway import get_llm

if TYPE_CHECKING:
    # Only for static type-checking of the "-> nx.Graph" annotations below
    # (deferred to strings by `from __future__ import annotations`, so
    # this branch never actually runs) -- not a real runtime import.
    import networkx as nx

load_dotenv()

MAX_CHUNKS_FOR_GRAPH = 15

llm = None  # allows test patching if needed, defaults to Model Gateway


def _salvage_truncated_json(raw: str):
    """
    Best-effort recovery for JSON cut off mid-response (e.g. hit the token
    limit mid-string): trims back to the last fully-closed '}', then closes
    any brackets the truncation left open, and retries json.loads once.
    Returns the parsed dict, or None if it still doesn't parse.
    """
    last_close = raw.rfind("}")
    if last_close == -1:
        return None

    salvaged = raw[:last_close + 1]

    # Track open '{'/'[' outside of string literals so we know what's left
    # unclosed. Not a full JSON tokenizer, but enough for this shape.
    stack = []
    in_string = False
    escape = False
    for ch in salvaged:
        if escape:
            escape = False
            continue
        if ch == "\\":
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch in "{[":
            stack.append(ch)
        elif ch in "}]" and stack:
            stack.pop()

    closers = {"{": "}", "[": "]"}
    salvaged += "".join(closers[ch] for ch in reversed(stack))

    try:
        return json.loads(salvaged)
    except (json.JSONDecodeError, ValueError):
        return None


def _extract_entities_relations(chunk: str) -> dict:
    """One LLM call: pulls entities + relations out of a single chunk as JSON."""
    prompt = f"""Extract the key entities and relationships from this text.

Text: {chunk}

Respond with ONLY valid JSON, no other text, in exactly this format:
{{"entities": ["Entity A", "Entity B"], "relations": [{{"source": "Entity A", "target": "Entity B", "type": "relation type"}}]}}

List at most 8 entities and at most 10 relations — only the most important ones.
If there are no clear entities or relations, respond with {{"entities": [], "relations": []}}."""

    try:
        active_llm = llm or get_llm("planning", text_length=len(prompt), temperature=0.0, max_tokens=2048)
        response = active_llm.invoke([HumanMessage(content=prompt)])
    except Exception as e:
        print(f"[knowledge_graph] LLM call failed, skipping chunk: {e}")
        return {"entities": [], "relations": []}

    raw = response.content.strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.lower().startswith("json"):
            raw = raw[4:]

    try:
        parsed = json.loads(raw)
        print("[knowledge_graph] Chunk parsed cleanly")
    except json.JSONDecodeError as e:
        print(f"[knowledge_graph] JSON parse failed ({e}), attempting salvage")
        parsed = _salvage_truncated_json(raw)
        if parsed is None:
            print("[knowledge_graph] Salvage failed, skipping chunk")
            return {"entities": [], "relations": []}
        print("[knowledge_graph] Chunk salvaged from truncated JSON")

    if not isinstance(parsed, dict):
        print("[knowledge_graph] Parsed JSON was not an object, skipping chunk")
        return {"entities": [], "relations": []}

    entities  = parsed.get("entities", [])
    relations = parsed.get("relations", [])
    return {
        "entities":  entities if isinstance(entities, list) else [],
        "relations": relations if isinstance(relations, list) else [],
    }


def _record_chunk_index(graph: nx.Graph, node_name: str, chunk_index: int) -> None:
    """
    Adds chunk_index to node_name's "chunk_indices" attribute (a sorted
    list of every chunk position -- 0-based into the `chunks` list the
    caller passed in -- that entity was extracted from), creating the
    node if needed. An entity seen across multiple chunks accumulates
    all of them rather than only keeping the most recent one.
    """
    existing = set(graph.nodes[node_name]["chunk_indices"]) if graph.has_node(node_name) else set()
    existing.add(chunk_index)
    graph.add_node(node_name, chunk_indices=sorted(existing))


def build_graph(chunks: list) -> nx.Graph:
    """
    Builds a knowledge graph from document chunks. Runs one LLM call per
    chunk (capped at MAX_CHUNKS_FOR_GRAPH to control API cost) to extract
    entities + relations, then merges them into a single graph, folding
    duplicate entity names together case-insensitively.

    Each node also carries a "chunk_indices" attribute -- see
    _record_chunk_index -- so chunk-to-entity provenance survives past
    this function instead of being discarded once extraction is done
    (see app/source_explorer.py, which reads it back out).
    """
    import networkx as nx

    graph = nx.Graph()
    name_map = {}  # lowercase name -> canonical display name

    def canonical(name: str) -> str:
        key = name.strip().lower()
        if key not in name_map:
            name_map[key] = name.strip()
        return name_map[key]

    for chunk_index, chunk in enumerate(chunks[:MAX_CHUNKS_FOR_GRAPH]):
        extracted = _extract_entities_relations(chunk)

        for entity in extracted["entities"]:
            if isinstance(entity, str) and entity.strip():
                _record_chunk_index(graph, canonical(entity), chunk_index)

        for rel in extracted["relations"]:
            if not isinstance(rel, dict):
                continue
            source = rel.get("source")
            target = rel.get("target")
            if not source or not target:
                continue
            src_name = canonical(str(source))
            tgt_name = canonical(str(target))
            _record_chunk_index(graph, src_name, chunk_index)
            _record_chunk_index(graph, tgt_name, chunk_index)
            graph.add_edge(src_name, tgt_name, type=rel.get("type", "related_to"))

    return graph


def expand_query_with_graph(query: str, graph) -> list:
    """
    Looks for document-graph entities mentioned in the query (simple
    case-insensitive substring match) and returns a small, deduped list
    of their most-connected neighbor entities — extra search terms that
    graph-adjacent chunks might use even if the query doesn't say them
    directly.

    Returns [] if there's no graph, the graph is empty, or nothing matches.
    """
    if graph is None or graph.number_of_nodes() == 0:
        return []

    query_lower = query.lower()
    query_words = query_lower.split()

    matched_nodes = []
    for node in graph.nodes():
        node_lower = str(node).lower().strip()
        if not node_lower:
            continue
        if node_lower in query_lower or any(node_lower in w for w in query_words):
            matched_nodes.append(node)

    matched_lower = {str(n).lower() for n in matched_nodes}

    expanded = []
    for node in matched_nodes:
        if len(expanded) >= 5:
            break
        top_neighbors = sorted(graph.neighbors(node), key=lambda n: graph.degree(n), reverse=True)[:3]
        for neighbor in top_neighbors:
            if len(expanded) >= 5:
                break
            if neighbor in expanded or str(neighbor).lower() in matched_lower:
                continue
            expanded.append(neighbor)

    return expanded


def get_graph_stats(graph: nx.Graph) -> dict:
    """Returns node count, edge count, and the top 5 nodes by degree."""
    top_nodes = sorted(graph.degree, key=lambda item: item[1], reverse=True)[:5]
    return {
        "node_count": graph.number_of_nodes(),
        "edge_count": graph.number_of_edges(),
        "top_nodes": [{"name": name, "degree": degree} for name, degree in top_nodes],
    }


def render_graph_png(graph: nx.Graph) -> str:
    """
    Draws the graph with matplotlib and saves it to a temp PNG.
    Renders citation relations with distinct colors and line styles.
    Returns the file path, or None if the graph has no nodes.
    """
    if graph is None or graph.number_of_nodes() == 0:
        return None

    import networkx as nx
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(8, 6))
    pos = nx.spring_layout(graph, seed=42)

    # Draw nodes and labels
    nx.draw_networkx_nodes(
        graph, pos, ax=ax,
        node_color="#2E86C1",
        node_size=800,
    )
    nx.draw_networkx_labels(
        graph, pos, ax=ax,
        font_size=7,
        font_color="white",
    )

    # Partition edges by relation type for distinct visual styling
    edge_groups = {
        "cites": [],
        "authored-by": [],
        "derived-from": [],
        "default": [],
    }

    for u, v, data in graph.edges(data=True):
        rel_type = data.get("type", "").lower() if isinstance(data, dict) else ""
        if rel_type in edge_groups:
            edge_groups[rel_type].append((u, v))
        else:
            edge_groups["default"].append((u, v))

    style_specs = {
        "cites": {"color": "#E67E22", "style": "dashed", "width": 1.8},
        "authored-by": {"color": "#27AE60", "style": "dotted", "width": 1.8},
        "derived-from": {"color": "#8E44AD", "style": "dashdot", "width": 1.8},
        "default": {"color": "#9BB8D4", "style": "solid", "width": 1.2},
    }

    for key, edges in edge_groups.items():
        if edges:
            spec = style_specs[key]
            nx.draw_networkx_edges(
                graph, pos, edgelist=edges, ax=ax,
                edge_color=spec["color"],
                style=spec["style"],
                width=spec["width"],
            )

    ax.axis("off")
    fig.tight_layout()

    out_path = os.path.join(tempfile.gettempdir(), "ark_knowledge_graph.png")
    fig.savefig(out_path, dpi=120)
    plt.close(fig)
    return out_path


# =====================================================================
# Citation & Authorship Graph Layer (Additive)
# =====================================================================

def _extract_citation_relations(chunk: str) -> dict:
    """
    One LLM call: extracts citation, authorship, and provenance relations
    ("cites", "authored-by", "derived-from") from an academic/document text chunk.
    """
    prompt = f"""Extract citation, authorship, and academic provenance relationships from this text.

Target relation types:
- "cites": Paper/work citing or referencing another paper/work/author
- "authored-by": Paper/work created or written by an author/researcher
- "derived-from": Model, method, paper, or dataset derived from or building directly upon an earlier work

Text: {chunk}

Respond with ONLY valid JSON, no other text, in exactly this format:
{{"entities": ["Entity A", "Entity B"], "relations": [{{"source": "Entity A", "target": "Entity B", "type": "cites"}}]}}

Allowed values for "type": "cites", "authored-by", "derived-from".
List at most 8 entities and at most 10 relations — only the most important ones.
If there are no citation or authorship relations, respond with {{"entities": [], "relations": []}}."""

    try:
        active_llm = llm or get_llm("planning", text_length=len(prompt), temperature=0.0, max_tokens=2048)
        response = active_llm.invoke([HumanMessage(content=prompt)])
    except Exception as e:
        print(f"[knowledge_graph] Citation extraction LLM call failed, skipping chunk: {e}")
        return {"entities": [], "relations": []}

    raw = response.content.strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.lower().startswith("json"):
            raw = raw[4:]

    try:
        parsed = json.loads(raw)
        print("[knowledge_graph] Citation chunk parsed cleanly")
    except json.JSONDecodeError as e:
        print(f"[knowledge_graph] Citation JSON parse failed ({e}), attempting salvage")
        parsed = _salvage_truncated_json(raw)
        if parsed is None:
            print("[knowledge_graph] Citation salvage failed, skipping chunk")
            return {"entities": [], "relations": []}
        print("[knowledge_graph] Citation chunk salvaged from truncated JSON")

    if not isinstance(parsed, dict):
        print("[knowledge_graph] Parsed citation JSON was not an object, skipping chunk")
        return {"entities": [], "relations": []}

    entities = parsed.get("entities", [])
    raw_relations = parsed.get("relations", [])

    valid_entities = [e.strip() for e in entities if isinstance(e, str) and e.strip()]
    valid_relations = []
    if isinstance(raw_relations, list):
        for r in raw_relations:
            if not isinstance(r, dict):
                continue
            src = r.get("source")
            tgt = r.get("target")
            rel_type = r.get("type", "cites")
            if src and tgt and isinstance(src, str) and isinstance(tgt, str) and src.strip() and tgt.strip():
                clean_type = str(rel_type).strip().lower()
                if clean_type not in {"cites", "authored-by", "derived-from"}:
                    clean_type = "cites"
                valid_relations.append({
                    "source": src.strip(),
                    "target": tgt.strip(),
                    "type": clean_type
                })

    return {
        "entities": valid_entities,
        "relations": valid_relations,
    }


def build_citation_graph(chunks: list, max_chunks: int = MAX_CHUNKS_FOR_GRAPH) -> nx.Graph:
    """
    Builds a citation and authorship knowledge graph from document chunks.
    Runs one LLM call per chunk to extract citation relations ("cites",
    "authored-by", "derived-from") and folds duplicate entities together
    case-insensitively. Nodes carry a "chunk_indices" attribute -- see
    _record_chunk_index -- same as build_graph().
    """
    import networkx as nx

    graph = nx.Graph()
    if not chunks:
        return graph

    name_map = {}  # lowercase name -> canonical display name

    def canonical(name: str) -> str:
        key = name.strip().lower()
        if key not in name_map:
            name_map[key] = name.strip()
        return name_map[key]

    for chunk_index, chunk in enumerate(chunks[:max_chunks]):
        extracted = _extract_citation_relations(chunk)

        for entity in extracted["entities"]:
            if isinstance(entity, str) and entity.strip():
                _record_chunk_index(graph, canonical(entity), chunk_index)

        for rel in extracted["relations"]:
            if not isinstance(rel, dict):
                continue
            source = rel.get("source")
            target = rel.get("target")
            if not source or not target:
                continue
            src_canon = canonical(str(source))
            tgt_canon = canonical(str(target))
            _record_chunk_index(graph, src_canon, chunk_index)
            _record_chunk_index(graph, tgt_canon, chunk_index)
            graph.add_edge(
                src_canon,
                tgt_canon,
                source=src_canon,
                target=tgt_canon,
                type=rel.get("type", "cites"),
                category="citation"
            )

    return graph


def merge_citation_graph(base_graph: nx.Graph, citation_graph: nx.Graph) -> nx.Graph:
    """
    Merges citation graph nodes and relations into a base graph (or returns a combined graph),
    preserving both general entity relations and citation relations.
    """
    import networkx as nx

    merged = nx.Graph()

    if base_graph is not None:
        for node, data in base_graph.nodes(data=True):
            merged.add_node(node, **data)
        for u, v, data in base_graph.edges(data=True):
            merged.add_edge(u, v, **data)

    if citation_graph is not None:
        for node, data in citation_graph.nodes(data=True):
            if not merged.has_node(node):
                merged.add_node(node, **data)
            else:
                # When node already exists in both graphs:
                # 1. Combine chunk_indices from both sources into a sorted, deduplicated union
                if "chunk_indices" in merged.nodes[node] or "chunk_indices" in data:
                    base_chunks = merged.nodes[node].get("chunk_indices") or []
                    cite_chunks = data.get("chunk_indices") or []
                    merged.nodes[node]["chunk_indices"] = sorted(set(base_chunks) | set(cite_chunks))

                # 2. Preserve any citation-specific attributes without clobbering existing base attributes
                for k, v in data.items():
                    if k != "chunk_indices" and k not in merged.nodes[node]:
                        merged.nodes[node][k] = v

        for u, v, data in citation_graph.edges(data=True):
            if merged.has_edge(u, v):
                merged[u][v].update(data)
            else:
                merged.add_edge(u, v, **data)

    return merged


def get_citation_lineage(graph: nx.Graph, entity_name: str) -> dict:
    """
    Finds citation, authorship, and derived-work relationships for a given entity.
    Returns:
      {
        "cites": [...],
        "cited_by": [...],
        "authors": [...],
        "derived_from": [...],
        "derivatives": [...]
      }
    """
    lineage = {
        "cites": [],
        "cited_by": [],
        "authors": [],
        "derived_from": [],
        "derivatives": [],
    }
    if graph is None or not graph.has_node(entity_name):
        return lineage

    for neighbor in graph.neighbors(entity_name):
        edge_data = graph.get_edge_data(entity_name, neighbor) or {}
        rel_type = str(edge_data.get("type", "")).lower()
        src = edge_data.get("source")
        tgt = edge_data.get("target")

        if rel_type == "authored-by":
            if tgt == entity_name:
                # entity is the author, neighbor is the work
                if neighbor not in lineage["authors"]:
                    lineage["authors"].append(neighbor)
            else:
                if neighbor not in lineage["authors"]:
                    lineage["authors"].append(neighbor)
        elif rel_type == "cites":
            if src == entity_name:
                if neighbor not in lineage["cites"]:
                    lineage["cites"].append(neighbor)
            elif tgt == entity_name:
                if neighbor not in lineage["cited_by"]:
                    lineage["cited_by"].append(neighbor)
            else:
                if neighbor not in lineage["cites"]:
                    lineage["cites"].append(neighbor)
        elif rel_type == "derived-from":
            if src == entity_name:
                if neighbor not in lineage["derived_from"]:
                    lineage["derived_from"].append(neighbor)
            elif tgt == entity_name:
                if neighbor not in lineage["derivatives"]:
                    lineage["derivatives"].append(neighbor)
            else:
                if neighbor not in lineage["derived_from"]:
                    lineage["derived_from"].append(neighbor)

    return lineage


def get_citation_stats(graph: nx.Graph) -> dict:
    """
    Returns summary statistics for citation relations in the graph:
    - total citation edges
    - counts per relation type ('cites', 'authored-by', 'derived-from')
    - top cited entities and top authors
    """
    if graph is None or graph.number_of_nodes() == 0:
        return {
            "total_citation_edges": 0,
            "relation_counts": {"cites": 0, "authored-by": 0, "derived-from": 0},
            "top_cited": [],
            "top_authors": [],
        }

    counts = {"cites": 0, "authored-by": 0, "derived-from": 0}
    cited_count = {}
    author_works = {}
    citation_edges_total = 0

    for u, v, data in graph.edges(data=True):
        rel_type = str(data.get("type", "")).lower() if isinstance(data, dict) else ""
        if rel_type in counts:
            counts[rel_type] += 1
            citation_edges_total += 1

            src = data.get("source")
            tgt = data.get("target")

            if rel_type == "cites":
                target_entity = tgt if tgt else v
                cited_count[target_entity] = cited_count.get(target_entity, 0) + 1
            elif rel_type == "authored-by":
                target_author = tgt if tgt else v
                author_works[target_author] = author_works.get(target_author, 0) + 1

    top_cited = sorted([{"name": k, "citations": v} for k, v in cited_count.items()],
                       key=lambda x: x["citations"], reverse=True)[:5]
    top_authors = sorted([{"name": k, "works": v} for k, v in author_works.items()],
                         key=lambda x: x["works"], reverse=True)[:5]

    return {
        "total_citation_edges": citation_edges_total,
        "relation_counts": counts,
        "top_cited": top_cited,
        "top_authors": top_authors,
    }
