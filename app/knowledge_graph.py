import json
import os
import tempfile
import networkx as nx
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from langchain_groq import ChatGroq
from langchain_core.messages import HumanMessage
from dotenv import load_dotenv

load_dotenv()

MAX_CHUNKS_FOR_GRAPH = 15

llm = ChatGroq(
    api_key=os.getenv("GROQ_API_KEY"),
    model_name="openai/gpt-oss-120b",
    temperature=0.0,
    max_tokens=2048  # give extraction JSON enough room to close out cleanly
)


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
        response = llm.invoke([HumanMessage(content=prompt)])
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


def build_graph(chunks: list) -> nx.Graph:
    """
    Builds a knowledge graph from document chunks. Runs one LLM call per
    chunk (capped at MAX_CHUNKS_FOR_GRAPH to control API cost) to extract
    entities + relations, then merges them into a single graph, folding
    duplicate entity names together case-insensitively.
    """
    graph = nx.Graph()
    name_map = {}  # lowercase name -> canonical display name

    def canonical(name: str) -> str:
        key = name.strip().lower()
        if key not in name_map:
            name_map[key] = name.strip()
        return name_map[key]

    for chunk in chunks[:MAX_CHUNKS_FOR_GRAPH]:
        extracted = _extract_entities_relations(chunk)

        for entity in extracted["entities"]:
            if isinstance(entity, str) and entity.strip():
                graph.add_node(canonical(entity))

        for rel in extracted["relations"]:
            if not isinstance(rel, dict):
                continue
            source = rel.get("source")
            target = rel.get("target")
            if not source or not target:
                continue
            graph.add_edge(canonical(str(source)), canonical(str(target)),
                            type=rel.get("type", "related_to"))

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
    Returns the file path, or None if the graph has no nodes.
    """
    if graph.number_of_nodes() == 0:
        return None

    fig, ax = plt.subplots(figsize=(8, 6))
    pos = nx.spring_layout(graph, seed=42)
    nx.draw(
        graph, pos, ax=ax,
        with_labels=True,
        node_color="#2E86C1",
        node_size=800,
        font_size=7,
        font_color="white",
        edge_color="#9BB8D4",
    )
    fig.tight_layout()

    out_path = os.path.join(tempfile.gettempdir(), "ark_knowledge_graph.png")
    fig.savefig(out_path, dpi=120)
    plt.close(fig)
    return out_path
