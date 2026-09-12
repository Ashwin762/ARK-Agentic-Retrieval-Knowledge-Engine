"""
Source Explorer: read-only browsing of a processed document's internals
-- its chunks, and (where genuinely trackable) which knowledge-graph
entities came from which chunk.

Additive only: never mutates retriever.py's module state beyond calling
its own public, idempotent load_vector_store() as a lazy fallback (e.g.
right after an app restart, before any document has been reprocessed
this session), and never touches doc_mode.py's pipeline.

── What step 3 of this task found, checked (not assumed) ──────────────
Before writing get_entities_for_chunk(), I read knowledge_graph.py's
build_graph()/build_citation_graph() as they existed before this file
was added: neither retained any chunk-to-entity mapping. Both looped
over chunks, called an LLM extraction per chunk, and did
`graph.add_node(canonical(entity))` with no attributes at all -- the
association between "this entity" and "the chunk it came from" was
discarded the moment the loop moved to the next chunk. There was no
existing provenance to read.

Since it was a small, safe addition (no test asserted build_graph()'s
or build_citation_graph()'s exact node-attribute shape, and every
downstream consumer of these graphs -- get_graph_stats, get_citation_stats,
expand_query_with_graph, render_graph_png, merge_citation_graph -- either
ignores node attributes entirely or only reads specific known edge keys
it doesn't collide with), both functions now record a "chunk_indices"
attribute per node (see knowledge_graph._record_chunk_index). This file
reads that attribute back out. Graphs persisted before that change
(or freshly loaded but empty) won't have it -- get_entities_for_chunk()
reports that honestly via "tracked": False rather than returning an
empty list indistinguishable from "genuinely zero entities here."

Known limitation, found while checking this (not fixed here -- it would
mean touching a third function, merge_citation_graph(), beyond the
"minimal addition" scope of this task): merge_citation_graph() only
copies a citation-graph node's attributes in when that node doesn't
already exist in the base graph. If the same entity appears in both
the general graph and the citation graph, the citation graph's
chunk_indices for that node are silently dropped in the merge -- so an
entity's chunk attribution can be incomplete for entities that show up
in both extraction passes. Confirmed live, not guessed.
"""

import os

from app import retriever
from app.graph_store import load_graph

PREVIEW_LENGTH = 150


def get_document_chunks() -> list:
    """
    Returns every currently-loaded document chunk: index, a short
    preview, and character count. Read-only -- the only state change
    possible here is the lazy load_vector_store() fallback below, which
    retriever.py already exposes as a public, idempotent function (it's
    a no-op if no persisted store exists yet).
    """
    if not retriever.stored_chunks:
        retriever.load_vector_store()

    return [
        {
            "index": i,
            "preview": (chunk[:PREVIEW_LENGTH] + "...") if len(chunk) > PREVIEW_LENGTH else chunk,
            "char_count": len(chunk),
        }
        for i, chunk in enumerate(retriever.stored_chunks)
    ]


def get_chunk_full_text(chunk_index: int) -> str:
    """Full text of one chunk by index. Returns a clear message for an out-of-range index -- never raises."""
    if not retriever.stored_chunks:
        retriever.load_vector_store()

    if not isinstance(chunk_index, int) or chunk_index < 0 or chunk_index >= len(retriever.stored_chunks):
        return f"No chunk at index {chunk_index} — {len(retriever.stored_chunks)} chunk(s) currently loaded."

    return retriever.stored_chunks[chunk_index]


def get_entities_for_chunk(chunk_index: int) -> dict:
    """
    Cross-references the persisted knowledge graph (graph_store.load_graph())
    for entities whose "chunk_indices" attribute includes chunk_index.

    Returns {"tracked": bool, "entities": list[str], "reason": str}.
    "tracked" is False (with entities always []) when there's no graph
    loaded at all, or when the loaded graph predates chunk-level
    provenance tracking -- distinguishing "we don't know" from "we
    checked, and there are genuinely zero entities from this chunk."
    """
    graph = load_graph()

    if graph.number_of_nodes() == 0:
        return {"tracked": False, "entities": [], "reason": "No knowledge graph is currently loaded."}

    if not any("chunk_indices" in data for _, data in graph.nodes(data=True)):
        return {
            "tracked": False,
            "entities": [],
            "reason": "This graph was built before chunk-level provenance was tracked — "
                      "reprocess the document to get per-chunk entity attribution.",
        }

    entities = sorted(
        node for node, data in graph.nodes(data=True)
        if chunk_index in data.get("chunk_indices", [])
    )
    return {"tracked": True, "entities": entities, "reason": ""}
