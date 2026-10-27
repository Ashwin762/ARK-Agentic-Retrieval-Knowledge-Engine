"""
Additive multi-document storage layer for ARK.

Each processed document gets its own on-disk namespace under
vector_store/documents/<doc_id>/ -- its own FAISS index, chunk list,
BM25 index, and (best-effort) knowledge graph -- entirely separate from
the single-document global state in app/retriever.py (module-level
index/stored_chunks/bm25_index) and app/doc_mode.py's module-level
document_graph, neither of which this module reads or writes.

This is purely additive: nothing in the existing single-document path
(process_document/ask_document, the orchestrator's document_qa route,
or discover_and_answer's existing single-file selection) imports or
calls anything here. It exists so a NEW caller (doc_mode.ask_across_
documents, and discover_and_answer's new multi-file branch) can
retrieve from more than one document's content without disturbing the
existing single "current document" slot at all.

doc_id is content-hashed (sha256 of the file bytes, not the path), so
reprocessing the identical file reuses the same namespace instead of
creating a duplicate -- e.g. discover_and_answer re-selecting the same
watched file across two different questions.
"""

import hashlib
import json
import os
import pickle
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import faiss
import numpy as np
from rank_bm25 import BM25Okapi

from app.embedder_config import LOW_MEMORY_MODE, LOW_MEMORY_MAX_CHUNKS, SKIP_KNOWLEDGE_GRAPH
from app.embedding_gateway import get_embedder
from app.retriever import _hybrid_rrf_search

# Same wrapper-name pattern as app/retriever.py: embed_texts is kept as a
# plain MODULE-LEVEL name (not inlined at its call site below) so this
# file's provider choice stays swappable via ARK_EMBEDDING_PROVIDER
# (app.embedding_gateway.get_embedder() reads it fresh on every call),
# while any existing/future `monkeypatch.setattr(multi_doc_store,
# "embed_texts", ...)` keeps working exactly as it would have against the
# old direct `from app.embedder import embed_texts` alias. Without this
# fix, a Jina-provider deployment's discover_and_answer multi-file path
# would still call app.embedder's local 384-dim embedder directly against
# a 1024-dim Jina-built index -- a real break, not a cosmetic one.
def embed_texts(texts):
    return get_embedder().embed_texts(texts)

try:
    from app.knowledge_graph import build_graph, build_citation_graph, merge_citation_graph
    from networkx import node_link_data
    _GRAPH_SUPPORT = True
except ImportError:
    _GRAPH_SUPPORT = False

DOCUMENTS_DIR = os.path.join("vector_store", "documents")
REGISTRY_PATH = os.path.join("vector_store", "documents_registry.json")


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", name).strip("_").lower()
    return slug or "document"


def compute_doc_id(file_path: str) -> str:
    """Content-hashed, not path-hashed: sha256(file bytes)[:8], prefixed
    with a human-readable slug of the filename for browsable folder names."""
    with open(file_path, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()[:8]
    filename = os.path.splitext(os.path.basename(file_path))[0]
    return f"{_slugify(filename)}_{digest}"


def _doc_dir(doc_id: str) -> str:
    return os.path.join(DOCUMENTS_DIR, doc_id)


def _load_registry() -> Dict[str, Any]:
    if not os.path.exists(REGISTRY_PATH):
        return {"documents": []}
    try:
        with open(REGISTRY_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {"documents": []}


def _save_registry(data: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(REGISTRY_PATH) or ".", exist_ok=True)
    with open(REGISTRY_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def _upsert_registry_entry(entry: Dict[str, Any]) -> None:
    data = _load_registry()
    docs = [d for d in data.get("documents", []) if d.get("doc_id") != entry["doc_id"]]
    docs.append(entry)
    data["documents"] = docs
    _save_registry(data)


def process_document_indexed(file_path: str) -> Dict[str, Any]:
    """
    Processes a document into its OWN namespaced folder under
    vector_store/documents/<doc_id>/. Does not touch retriever.py's
    global index/stored_chunks/bm25_index or doc_mode.py's global
    document_graph at all -- the single-document path is completely
    unaffected by calling this.

    Reuses doc_mode.py's load_pdf()/chunk_text() (lazy-imported to avoid
    a circular import with doc_mode.py, which itself calls into this
    module for ask_across_documents()) rather than duplicating PDF
    parsing/chunking logic.
    """
    from app.doc_mode import load_pdf, chunk_text  # lazy: avoids a module-level import cycle

    doc_id = compute_doc_id(file_path)
    doc_dir = _doc_dir(doc_id)
    os.makedirs(doc_dir, exist_ok=True)

    text = load_pdf(file_path)
    if not text:
        return {"success": False, "message": "Could not extract text from PDF"}

    chunks = chunk_text(text)

    # ARK_LOW_MEMORY_MODE document-size safety cap -- same enforcement and
    # same reasoning as app/doc_mode.py's process_document() (see
    # app/embedder.py's LOW_MEMORY_MAX_CHUNKS and DEPLOYMENT.md): real
    # measurement showed this per-document limit keeps steady-state memory
    # safe whether it's one document reprocessed repeatedly OR several
    # different documents processed in one discover_and_answer multi-file
    # call (this function's own real caller, via app/tool_registry.py) --
    # no separate aggregate/running-total cap across documents was needed,
    # verified empirically for both paths.
    if LOW_MEMORY_MODE and len(chunks) > LOW_MEMORY_MAX_CHUNKS:
        return {
            "success": False,
            "message": (
                f"This document has {len(chunks)} chunks, which exceeds the "
                f"{LOW_MEMORY_MAX_CHUNKS}-chunk limit for this deployment's "
                f"low-memory mode (ARK_LOW_MEMORY_MODE). This limit exists to "
                f"keep real memory usage safely under this deployment's RAM "
                f"limit -- processing a larger document risks the server "
                f"running out of memory. Try a shorter document or an excerpt, "
                f"or use a deployment without ARK_LOW_MEMORY_MODE set."
            ),
        }

    embeddings = embed_texts(chunks)
    dimension = embeddings.shape[1]
    index = faiss.IndexFlatL2(dimension)
    index.add(embeddings.astype(np.float32))

    tokenized = [c.lower().split() for c in chunks]
    bm25_index = BM25Okapi(tokenized)

    faiss.write_index(index, os.path.join(doc_dir, "index.faiss"))
    with open(os.path.join(doc_dir, "chunks.pkl"), "wb") as f:
        pickle.dump(chunks, f)
    with open(os.path.join(doc_dir, "bm25.pkl"), "wb") as f:
        pickle.dump(bm25_index, f)

    # Best-effort per-document knowledge graph -- never blocks processing.
    # No cross-document graph expansion in this version (see design notes):
    # each document's graph stays in its own folder, un-merged.
    if SKIP_KNOWLEDGE_GRAPH:
        print(f"[multi_doc_store] ARK_SKIP_KNOWLEDGE_GRAPH is set -- skipping graph construction "
              f"for '{doc_id}' entirely (zero graph LLM calls).")
    elif _GRAPH_SUPPORT:
        try:
            doc_graph = build_graph(chunks)
            citation_graph = build_citation_graph(chunks)
            doc_graph = merge_citation_graph(doc_graph, citation_graph)
            with open(os.path.join(doc_dir, "knowledge_graph.json"), "w", encoding="utf-8") as f:
                json.dump(node_link_data(doc_graph, edges="edges"), f, indent=2)
        except Exception as e:
            print(f"[multi_doc_store] Failed to build per-document graph for '{doc_id}', continuing without it: {e}")

    meta = {
        "doc_id": doc_id,
        "filename": os.path.basename(file_path),
        "source_path": os.path.abspath(file_path),
        "processed_at": datetime.now(timezone.utc).isoformat(),
        "chunk_count": len(chunks),
        "characters": len(text),
    }
    with open(os.path.join(doc_dir, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)
    _upsert_registry_entry(meta)

    return {"success": True, "doc_id": doc_id, "chunks": len(chunks), "characters": len(text)}


def load_document_store(doc_id: str) -> Dict[str, Any]:
    """
    Loads one document's index/chunks/bm25 into a plain dict -- NOT into
    any module global. Loading document B must never clobber document
    A's already-loaded state; that global-overwrite behavior is exactly
    the single-document limitation this whole feature exists to get past.
    """
    doc_dir = _doc_dir(doc_id)
    index_path = os.path.join(doc_dir, "index.faiss")
    chunks_path = os.path.join(doc_dir, "chunks.pkl")
    bm25_path = os.path.join(doc_dir, "bm25.pkl")

    if not (os.path.exists(index_path) and os.path.exists(chunks_path)):
        raise FileNotFoundError(f"No processed document store found for doc_id '{doc_id}'.")

    index = faiss.read_index(index_path)
    with open(chunks_path, "rb") as f:
        chunks = pickle.load(f)
    bm25_index = None
    if os.path.exists(bm25_path):
        with open(bm25_path, "rb") as f:
            bm25_index = pickle.load(f)

    return {"doc_id": doc_id, "index": index, "chunks": chunks, "bm25_index": bm25_index}


def retrieve_from_document(doc_id: str, query: str, top_k: int = 5) -> List[Dict[str, Any]]:
    """
    Same hybrid BM25 + semantic RRF fusion as retriever.retrieve() --
    shares retriever._hybrid_rrf_search() rather than duplicating the
    fusion math -- run against one specific document's own loaded index.
    """
    store = load_document_store(doc_id)
    results = _hybrid_rrf_search(query, store["index"], store["chunks"], store["bm25_index"], top_k)
    for r in results:
        r["doc_id"] = doc_id
    return results


def list_processed_documents() -> List[Dict[str, Any]]:
    return _load_registry().get("documents", [])


def get_document_meta(doc_id: str) -> Optional[Dict[str, Any]]:
    for d in list_processed_documents():
        if d.get("doc_id") == doc_id:
            return d
    return None
