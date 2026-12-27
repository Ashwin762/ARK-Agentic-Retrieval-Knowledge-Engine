"""
Builds the fixed, multi-document corpus for the paper retrieval benchmark
(eval/corpus/corpus_manifest.json's 4 real arXiv PDFs) into ONE shared
index -- reuses app.doc_mode.load_pdf / chunk_text and app.retriever.
build_vector_store exactly as-is (no product code modified); this file
only composes them for a multi-file input.

Each document is extracted and chunked SEPARATELY (never one chunk
straddling two different papers), then concatenated into one global
chunk list in a fixed, deterministic order (corpus_manifest.json's
document order). Each chunk gets a stable id "<doc_id>#<local_index>"
so gold_chunk_ids in questions.json can reference an exact, reproducible
chunk -- this is the piece "do not change the corpus after question
writing starts" protects: re-running this script against the SAME PDFs
produces the SAME chunk ids in the SAME order every time (pure function
of the fixed corpus + the existing, unmodified chunk_text()).

Writes:
  eval/corpus/chunks_manifest.json  -- [{chunk_id, doc_id, text}, ...],
    the single source of truth both question-writing and the ablation
    runner read chunk text from.
  eval/eval_corpus_vector_store/    -- FAISS index + BM25 + chunks.pkl,
    built via the real, unmodified retriever.build_vector_store().
  eval/eval_corpus_graph.json       -- the real knowledge graph (build_
    graph + build_citation_graph), built ONCE here, reused for every
    question's full_system config (graph construction is a per-corpus
    setup cost, not a per-question one).

Run: python eval/corpus_setup.py
"""

import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.doc_mode import load_pdf, chunk_text
from app import retriever

CORPUS_DIR = os.path.join(os.path.dirname(__file__), "corpus")
MANIFEST_PATH = os.path.join(CORPUS_DIR, "corpus_manifest.json")
CHUNKS_MANIFEST_PATH = os.path.join(CORPUS_DIR, "chunks_manifest.json")

VECTOR_STORE_DIR = os.path.join(os.path.dirname(__file__), "eval_corpus_vector_store")
GRAPH_PATH = os.path.join(os.path.dirname(__file__), "eval_corpus_graph.json")


def _load_manifest() -> dict:
    with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def _verify_corpus_integrity(manifest: dict) -> None:
    """Fails loudly if any corpus PDF's real on-disk SHA-256 no longer
    matches corpus_manifest.json -- the corpus must not have changed
    after question writing started."""
    for doc in manifest["documents"]:
        path = os.path.join(CORPUS_DIR, doc["filename"])
        with open(path, "rb") as f:
            real_sha = hashlib.sha256(f.read()).hexdigest()
        if real_sha != doc["sha256"]:
            raise RuntimeError(
                f"CORPUS INTEGRITY FAILURE: {doc['filename']} on disk (sha256={real_sha}) "
                f"no longer matches corpus_manifest.json (sha256={doc['sha256']}). "
                f"The corpus must not change after question writing starts -- stopping."
            )


def build_global_chunks(manifest: dict) -> tuple:
    """Returns (global_chunks, per_doc_chunk_texts) -- global_chunks is
    [{chunk_id, doc_id, text}, ...] in fixed document order; per_doc_
    chunk_texts is {doc_id: [chunk_text, ...]}, needed separately for
    per-document graph construction below (see build_combined_graph)."""
    global_chunks = []
    per_doc_chunk_texts = {}
    for doc in manifest["documents"]:
        path = os.path.join(CORPUS_DIR, doc["filename"])
        text = load_pdf(path)
        doc_chunks = chunk_text(text)
        per_doc_chunk_texts[doc["doc_id"]] = doc_chunks
        for i, chunk in enumerate(doc_chunks):
            global_chunks.append({
                "chunk_id": f"{doc['doc_id']}#{i}",
                "doc_id": doc["doc_id"],
                "text": chunk,
            })
        print(f"  {doc['doc_id']}: {len(text.split())} words -> {len(doc_chunks)} chunks")
    return global_chunks, per_doc_chunk_texts


def build_combined_graph(per_doc_chunk_texts: dict):
    """
    Builds ONE knowledge/citation graph per document (matching app.
    multi_doc_store.py's own established pattern for a multi-document
    corpus -- real product code calling build_graph()/
    build_citation_graph() once per document, never modified here), then
    merges all of them into one combined graph via the existing, generic
    merge_citation_graph() (confirmed generic: it unions two arbitrary
    nx.Graph objects, nothing citation-specific in the merge logic
    itself).

    Deliberately NOT one build_graph() call over the whole concatenated
    corpus: app.knowledge_graph.MAX_CHUNKS_FOR_GRAPH=15 is a real,
    unmodified product constant -- calling it once over 100+ merged
    chunks would cap graph coverage at the first ~15 chunks of
    document 1 only, giving zero graph coverage to documents 2-4. Per-
    document calls give each document its own real (up to 15-chunk)
    graph pass instead, exactly as multi_doc_store.py already does for
    its own multi-document users.

    Known, honestly-reported limitation: each document's build_graph()
    records chunk_indices LOCAL to that document (0-based per document,
    not the global chunk_id scheme above) -- merging across documents
    can make a shared entity's chunk_indices ambiguous about which
    document a given index belongs to. This only affects provenance
    display (app/source_explorer.py), not expand_query_with_graph()'s
    actual behavior (graph connectivity + node names only), which is
    the only thing this benchmark's full_system config relies on.
    """
    from app.knowledge_graph import build_graph, build_citation_graph, merge_citation_graph

    combined = None
    for doc_id, chunks in per_doc_chunk_texts.items():
        doc_graph = build_graph(chunks)
        doc_citation_graph = build_citation_graph(chunks)
        doc_combined = merge_citation_graph(doc_graph, doc_citation_graph)
        print(f"  {doc_id}: graph {doc_graph.number_of_nodes()} nodes/{doc_graph.number_of_edges()} edges, "
              f"citation {doc_citation_graph.number_of_nodes()} nodes/{doc_citation_graph.number_of_edges()} edges")
        combined = merge_citation_graph(combined, doc_combined)
    return combined


def main():
    manifest = _load_manifest()
    _verify_corpus_integrity(manifest)
    print(f"Corpus integrity verified: {len(manifest['documents'])} documents, real SHA-256 matches manifest.")

    print("Extracting and chunking each document separately...")
    global_chunks, per_doc_chunk_texts = build_global_chunks(manifest)
    print(f"Total chunks across corpus: {len(global_chunks)}")

    with open(CHUNKS_MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(global_chunks, f, indent=2)
    print(f"Wrote {CHUNKS_MANIFEST_PATH}")

    chunk_texts = [c["text"] for c in global_chunks]

    print("Embedding and building the real FAISS + BM25 index (app.retriever.build_vector_store, unmodified)...")
    os.makedirs(VECTOR_STORE_DIR, exist_ok=True)
    retriever.VECTOR_STORE_PATH = os.path.join(VECTOR_STORE_DIR, "index.faiss")
    retriever.CHUNKS_PATH = os.path.join(VECTOR_STORE_DIR, "chunks.pkl")
    retriever.BM25_PATH = os.path.join(VECTOR_STORE_DIR, "bm25.pkl")
    retriever.build_vector_store(chunk_texts)
    print(f"Vector store written to {VECTOR_STORE_DIR}")

    print("Building the real knowledge graph + citation graph (app.knowledge_graph, unmodified) -- one real pass PER DOCUMENT, then merged...")
    from networkx import node_link_data
    graph = build_combined_graph(per_doc_chunk_texts)
    with open(GRAPH_PATH, "w", encoding="utf-8") as f:
        json.dump(node_link_data(graph, edges="edges"), f, indent=2)
    print(f"Graph: {graph.number_of_nodes()} nodes, {graph.number_of_edges()} edges -> {GRAPH_PATH}")

    print("\nCorpus setup complete.")


if __name__ == "__main__":
    main()
