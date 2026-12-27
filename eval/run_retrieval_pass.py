"""
RETRIEVAL-ONLY PASS (Part B.1 of the runner split) -- computes Recall@5,
NDCG@5, and MRR for all five configurations against every question in
eval/questions.json. ZERO Groq LLM calls for any of them.

Supersedes eval/run_main_pass.py (removed) -- that script's bm25_only/
dense_only/hybrid_rrf logic is unchanged here; hybrid_rerank and
full_system are new in this file.

Configs:
  bm25_only      - BM25 search only. No LLM calls.
  dense_only     - FAISS search only. No LLM calls (uses the embedding
                   provider -- app.embedding_gateway -- not Groq).
  hybrid_rrf     - app.retriever.retrieve() as-is (BM25+FAISS fused by
                   RRF, k=60). No LLM calls.
  hybrid_rerank  - retrieve() + app.retriever.rerank(). rerank() uses a
                   LOCAL cross-encoder model (cross-encoder/ms-marco-
                   MiniLM-L-6-v2, confirmed from app/retriever.py's
                   _get_cross_encoder()) -- NOT an LLM call. Zero Groq
                   calls for this config's retrieval stage.
  full_system_retrieval_approx - an HONEST, EXPLICITLY LABELED
                   APPROXIMATION, not the real full_system pipeline. The
                   real full_system's retrieval stage (app.doc_mode.
                   _classify_query_type for adaptive candidate_pool/
                   final_k, and _plan_sub_questions for sub-question
                   expansion) are THEMSELVES real Groq LLM calls by
                   design -- there is no zero-LLM way to measure the
                   TRUE full_system retrieval stage, because routing and
                   planning are part of what "full_system" means. This
                   config instead measures hybrid+rerank retrieval PLUS
                   REAL graph expansion (app.knowledge_graph.expand_
                   query_with_graph -- pure networkx graph traversal,
                   zero LLM calls, confirmed) using FIXED DEFAULT routing
                   (candidate_pool=15, final_k=5, matching app.doc_mode.
                   DEFAULT_ROUTING) and the ORIGINAL question only (no
                   LLM-planned sub-questions). This isolates graph
                   expansion's real effect on top of hybrid_rerank at
                   zero LLM cost -- it will NOT match the true full_
                   system number the with-LLM pass (eval/run_answers_
                   pass.py) produces once routing+planning actually run.
                   Both numbers are reported separately, never conflated.

Results: eval/results/retrieval_<config>.jsonl, one line per question,
appended as each completes. Resumable: a question_id already present in
a config's file is skipped on re-run.
"""

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from app import retriever
from app import doc_mode
from app.knowledge_graph import expand_query_with_graph
from app.embedding_gateway import get_embedder

EVAL_DIR = os.path.dirname(os.path.abspath(__file__))
CORPUS_DIR = os.path.join(EVAL_DIR, "corpus")
VECTOR_STORE_DIR = os.path.join(EVAL_DIR, "eval_corpus_vector_store")
GRAPH_PATH = os.path.join(EVAL_DIR, "eval_corpus_graph.json")
QUESTIONS_PATH = os.path.join(EVAL_DIR, "questions.json")
RESULTS_DIR = os.path.join(EVAL_DIR, "results")

TOP_K = 5
DEFAULT_CANDIDATE_POOL = 15  # matches app.doc_mode.DEFAULT_ROUTING
CONFIGS = ["bm25_only", "dense_only", "hybrid_rrf", "hybrid_rerank", "full_system_retrieval_approx"]


def _load_corpus_state() -> dict:
    retriever.VECTOR_STORE_PATH = os.path.join(VECTOR_STORE_DIR, "index.faiss")
    retriever.CHUNKS_PATH = os.path.join(VECTOR_STORE_DIR, "chunks.pkl")
    retriever.BM25_PATH = os.path.join(VECTOR_STORE_DIR, "bm25.pkl")
    if not retriever.load_vector_store():
        raise RuntimeError(f"Could not load the pre-built vector store from {VECTOR_STORE_DIR} -- run eval/corpus_setup.py first.")

    with open(os.path.join(CORPUS_DIR, "chunks_manifest.json"), "r", encoding="utf-8") as f:
        chunk_manifest = json.load(f)
    text_to_chunk_id = {c["text"]: c["chunk_id"] for c in chunk_manifest}
    if len(text_to_chunk_id) != len(chunk_manifest):
        raise RuntimeError("Duplicate chunk text found in chunks_manifest.json -- the text->chunk_id lookup would be ambiguous.")

    import networkx as nx
    from networkx.readwrite import node_link_graph
    with open(GRAPH_PATH, "r", encoding="utf-8") as f:
        graph_data = json.load(f)
    doc_mode.document_graph = node_link_graph(graph_data, edges="edges")

    return text_to_chunk_id


def _chunk_ids_for(chunk_texts: list, text_to_chunk_id: dict) -> list:
    return [text_to_chunk_id.get(t) for t in chunk_texts]


def bm25_only_retrieve(query: str, top_k: int = TOP_K) -> list:
    tokenized = query.lower().split()
    scores = retriever.bm25_index.get_scores(tokenized)
    top_indices = np.argsort(scores)[::-1][:top_k]
    return [retriever.stored_chunks[int(idx)] for idx in top_indices if idx < len(retriever.stored_chunks)]


def dense_only_retrieve(query: str, top_k: int = TOP_K) -> list:
    query_embedding = get_embedder().embed_text(query).astype(np.float32).reshape(1, -1)
    _, sem_indices = retriever.index.search(query_embedding, top_k)
    return [retriever.stored_chunks[idx] for idx in sem_indices[0] if idx < len(retriever.stored_chunks)]


def hybrid_rrf_retrieve(query: str, top_k: int = TOP_K) -> list:
    return [r["chunk"] for r in retriever.retrieve(query, top_k=top_k)]


def hybrid_rerank_retrieve(query: str, top_k: int = TOP_K) -> list:
    candidates = retriever.retrieve(query, top_k=top_k * 3)
    if not candidates:
        return []
    return [r["chunk"] for r in retriever.rerank(query, candidates, top_k=top_k)]


def full_system_retrieval_approx(question: str, top_k: int = TOP_K) -> list:
    """Zero-LLM approximation -- see module docstring."""
    retrieval_queries = [question]
    try:
        graph_entities = expand_query_with_graph(question, doc_mode.document_graph)
        if graph_entities:
            retrieval_queries.append("chunks mentioning: " + ", ".join(graph_entities))
    except Exception:
        pass

    merged = {}
    for q in retrieval_queries:
        candidates = retriever.retrieve(q, top_k=DEFAULT_CANDIDATE_POOL)
        if not candidates:
            continue
        for r in retriever.rerank(q, candidates, top_k=top_k):
            existing = merged.get(r["chunk"])
            if existing is None or r["rerank_score"] > existing["rerank_score"]:
                merged[r["chunk"]] = r
    results = sorted(merged.values(), key=lambda r: r["rerank_score"], reverse=True)[:top_k]
    return [r["chunk"] for r in results]


RETRIEVE_FNS = {
    "bm25_only": bm25_only_retrieve,
    "dense_only": dense_only_retrieve,
    "hybrid_rrf": hybrid_rrf_retrieve,
    "hybrid_rerank": hybrid_rerank_retrieve,
    "full_system_retrieval_approx": full_system_retrieval_approx,
}


def _load_jsonl(path: str) -> list:
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _append_jsonl(path: str, record: dict) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


def run():
    os.makedirs(RESULTS_DIR, exist_ok=True)
    text_to_chunk_id = _load_corpus_state()
    print(f"Corpus loaded: {len(retriever.stored_chunks)} chunks, "
          f"graph {doc_mode.document_graph.number_of_nodes()} nodes/{doc_mode.document_graph.number_of_edges()} edges.")
    print("This pass makes ZERO Groq LLM calls for any configuration.\n")

    with open(QUESTIONS_PATH, "r", encoding="utf-8") as f:
        questions = json.load(f)

    for config in CONFIGS:
        out_path = os.path.join(RESULTS_DIR, f"retrieval_{config}.jsonl")
        done_ids = {r["id"] for r in _load_jsonl(out_path)}
        remaining = [q for q in questions if q["id"] not in done_ids]
        if not remaining:
            print(f"[{config}] already complete ({len(done_ids)} questions). Skipping.")
            continue
        print(f"=== Config: {config} ({len(remaining)} questions remaining of {len(questions)}) ===")

        for q in remaining:
            t0 = time.time()
            retrieved_texts = RETRIEVE_FNS[config](q["question"], TOP_K)
            retrieved_chunk_ids = _chunk_ids_for(retrieved_texts, text_to_chunk_id)
            elapsed = time.time() - t0
            record = {
                "id": q["id"],
                "category": q["category"],
                "config": config,
                "question": q["question"],
                "gold_chunk_ids": q["gold_chunk_ids"],
                "retrieved_chunk_ids": retrieved_chunk_ids,
                "elapsed_seconds": round(elapsed, 4),
            }
            _append_jsonl(out_path, record)
        print(f"  done: {out_path}")

    print("\nRetrieval-only pass complete (all 5 configs, zero LLM calls).")


if __name__ == "__main__":
    run()
