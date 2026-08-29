"""
Runs eval/benchmark.py's questions through 5 ablation configurations,
each isolating one architectural layer, and writes per-item results to
eval/results.json for eval/report.py to aggregate.

Reuses existing retriever.py/doc_mode.py functions throughout -- this
file only composes them differently per configuration, and does not
reimplement retrieval or generation logic. retriever.py itself is not
modified: vector-only and BM25-only isolation is done here by directly
using retriever.py's already-built `index`/`bm25_index`/`stored_chunks`
module state (the same state retrieve() itself reads), bypassing only
the RRF-fusion step that retrieve() always performs internally.

Configurations:
  vector_only       - FAISS search only, no BM25, no RRF, no rerank
  bm25_only         - BM25 search only, no FAISS, no RRF, no rerank
  hybrid_no_rerank  - retriever.retrieve() as-is (RRF-fused, no rerank)
  hybrid_rerank     - retriever.retrieve() + retriever.rerank()
  full_ark          - the real doc_mode.ask_document() pipeline:
                       adaptive routing, planner, graph expansion,
                       hybrid+rerank retrieval, reflection, and the
                       real evaluator confidence score

REAL COST WARNING: this makes many real Groq API calls (roughly 4
generation calls + a full ask_document() call, which itself can involve
5+ LLM calls, per benchmark question) plus one real knowledge-graph
build pass over the document. Expect several minutes and a non-trivial
number of tokens. Don't run this casually or on every commit.

Results are written to eval/results.json incrementally -- after every
benchmark item (all 5 configs), not just at the end -- and re-running
this script automatically resumes: any item_id already fully present
in results.json (all 5 configs recorded) is skipped, so an interruption
(rate limit, crash, Ctrl-C) never discards already-completed real API
work. Delete eval/results.json to force a full restart.
"""

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from app import retriever
from app import doc_mode
from app.doc_mode import process_document, _generate_answer, _retrieve_context, _plan_sub_questions, _classify_query_type
from app.knowledge_graph import expand_query_with_graph
from eval.benchmark import BENCHMARK, BENCHMARK_PDF_PATH
from eval.metrics import recall_at_k, precision_at_k, mrr

RESULTS_PATH = os.path.join(os.path.dirname(__file__), "results.json")
TOP_K = 5


def _build_context(results: list) -> str:
    return "\n\n".join(f"[Chunk {i + 1}]: {r['chunk']}" for i, r in enumerate(results))


def _generate_from_chunks(question: str, results: list) -> str:
    """Shared generation step for the 4 ablated (non-full-ARK) configs -- reuses doc_mode._generate_answer as-is."""
    if not results:
        return "The document does not contain sufficient information on this topic."
    context = _build_context(results)
    response = _generate_answer(question, context)
    return response.content


# ── Ablated retrieval layers (thin wrappers over retriever.py's existing, unmodified state/functions) ──

def vector_only_retrieve(query: str, top_k: int = TOP_K) -> list:
    if retriever.index is None and not retriever.load_vector_store():
        return []
    from app.embedder import embed_text
    query_embedding = embed_text(query).astype(np.float32).reshape(1, -1)
    _, sem_indices = retriever.index.search(query_embedding, top_k)
    return [{"chunk": retriever.stored_chunks[idx]} for idx in sem_indices[0] if idx < len(retriever.stored_chunks)]


def bm25_only_retrieve(query: str, top_k: int = TOP_K) -> list:
    if retriever.bm25_index is None and not retriever.load_vector_store():
        return []
    tokenized = query.lower().split()
    scores = retriever.bm25_index.get_scores(tokenized)
    top_indices = np.argsort(scores)[::-1][:top_k]
    return [{"chunk": retriever.stored_chunks[int(idx)]} for idx in top_indices if idx < len(retriever.stored_chunks)]


def hybrid_no_rerank_retrieve(query: str, top_k: int = TOP_K) -> list:
    return retriever.retrieve(query, top_k=top_k)


def hybrid_rerank_retrieve(query: str, top_k: int = TOP_K) -> list:
    candidates = retriever.retrieve(query, top_k=top_k * 3)
    if not candidates:
        return []
    return retriever.rerank(query, candidates, top_k=top_k)


ABLATED_CONFIGS = {
    "vector_only": vector_only_retrieve,
    "bm25_only": bm25_only_retrieve,
    "hybrid_no_rerank": hybrid_no_rerank_retrieve,
    "hybrid_rerank": hybrid_rerank_retrieve,
}
EXPECTED_CONFIGS = set(ABLATED_CONFIGS) | {"full_ark"}


def _load_existing_results() -> list:
    if not os.path.exists(RESULTS_PATH):
        return []
    with open(RESULTS_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def _completed_item_ids(results: list) -> set:
    """An item is done only once all 5 configs are recorded for it -- a
    partial item (e.g. crashed mid-way through its full_ark call) is
    treated as not-done and will be redone from scratch on resume, since
    ablation results are only meaningful once per-item as a complete set."""
    by_item = {}
    for r in results:
        by_item.setdefault(r["item_id"], set()).add(r["config"])
    return {item_id for item_id, configs in by_item.items() if configs >= EXPECTED_CONFIGS}


def _save_results(results: list) -> None:
    with open(RESULTS_PATH, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)


def _full_ark_retrieval_only(question: str) -> list:
    """
    Replicates ask_document()'s retrieval stage (routing, planning, graph
    expansion, adaptive hybrid+rerank retrieval) using the same private
    helpers ask_document() itself calls, so we get the *actual* full
    chunk list for fair metric computation -- ask_document()'s own
    "sources" field is truncated to 3 chunks at 200 chars each, which
    would understate recall/precision purely as a display artifact, not
    a real retrieval difference. This costs one extra (cheap,
    classification-sized) routing+planning pass beyond what the real
    ask_document() call below also does; not worth changing doc_mode.py's
    return contract to avoid.
    """
    routing = _classify_query_type(question)
    sub_questions = _plan_sub_questions(question)
    retrieval_queries = list(sub_questions)
    try:
        graph_entities = expand_query_with_graph(question, doc_mode.document_graph)
        if graph_entities:
            retrieval_queries.append("chunks mentioning: " + ", ".join(graph_entities))
    except Exception:
        pass
    results, _ = _retrieve_context(retrieval_queries, routing["candidate_pool"], routing["final_k"])
    return results


def run():
    all_results = _load_existing_results()
    done_ids = _completed_item_ids(all_results)
    if done_ids:
        # Drop any partial-item leftovers (e.g. a crash mid-item) so a
        # redo of that item doesn't end up with duplicate config records.
        all_results = [r for r in all_results if r["item_id"] in done_ids]
        print(f"Resuming: {len(done_ids)} item(s) already complete in {RESULTS_PATH}, skipping them.")

    remaining = [item for item in BENCHMARK if item["id"] not in done_ids]
    if not remaining:
        print("All benchmark items already complete. Nothing to do.")
        return

    print(f"Processing benchmark document: {BENCHMARK_PDF_PATH}")
    t0 = time.time()
    process_result = process_document(BENCHMARK_PDF_PATH)
    graph_nodes = doc_mode.document_graph.number_of_nodes() if doc_mode.document_graph else 0
    graph_edges = doc_mode.document_graph.number_of_edges() if doc_mode.document_graph else 0
    print(f"Indexed {process_result['chunks']} chunks. Knowledge graph: {graph_nodes} nodes, {graph_edges} edges. "
          f"({time.time() - t0:.1f}s)\n")

    llm_call_estimate = 0

    for item in remaining:
        question = item["question"]
        gold = item["gold_substrings"]
        print(f"=== {item['id']} ({item['category']}): {question}")
        item_records = []

        try:
            for config_name, retrieve_fn in ABLATED_CONFIGS.items():
                t = time.time()
                retrieved = retrieve_fn(question, TOP_K)
                retrieved_texts = [r["chunk"] for r in retrieved]
                answer = _generate_from_chunks(question, retrieved)
                llm_call_estimate += 1

                record = {
                    "item_id": item["id"],
                    "category": item["category"],
                    "config": config_name,
                    "retrieved_chunks": retrieved_texts,
                    "recall@5": recall_at_k(retrieved_texts, gold, TOP_K),
                    "precision@5": precision_at_k(retrieved_texts, gold, TOP_K),
                    "mrr": mrr(retrieved_texts, gold),
                    "answer": answer,
                    "confidence": None,
                    "knowledge_gap": None,
                }
                item_records.append(record)
                print(f"    [{config_name:18}] recall={record['recall@5']:.2f} "
                      f"precision={record['precision@5']:.2f} mrr={record['mrr']:.2f}  ({time.time() - t:.1f}s)")

            # Full ARK: the real, complete pipeline.
            t = time.time()
            retrieved_full = _full_ark_retrieval_only(question)
            retrieved_full_texts = [r["chunk"] for r in retrieved_full]
            real = doc_mode.ask_document(question)
            llm_call_estimate += 6  # routing + planning + (graph expansion is local) + generate + evaluate, +reflection sometimes

            record = {
                "item_id": item["id"],
                "category": item["category"],
                "config": "full_ark",
                "retrieved_chunks": retrieved_full_texts,
                "recall@5": recall_at_k(retrieved_full_texts, gold, TOP_K),
                "precision@5": precision_at_k(retrieved_full_texts, gold, TOP_K),
                "mrr": mrr(retrieved_full_texts, gold),
                "answer": real["answer"],
                "confidence": real["confidence"],
                "knowledge_gap": real["knowledge_gap"],
            }
            item_records.append(record)
            print(f"    [{'full_ark':18}] recall={record['recall@5']:.2f} "
                  f"precision={record['precision@5']:.2f} mrr={record['mrr']:.2f} "
                  f"confidence={real['confidence']:.2f} knowledge_gap={real['knowledge_gap']}  ({time.time() - t:.1f}s)")
            print()

        except Exception as exc:
            # Save whatever complete items we already have -- this item's
            # partial records are discarded (see _completed_item_ids) so a
            # future resume redoes it cleanly rather than duplicating.
            _save_results(all_results)
            print(f"\n!!! Failed on item '{item['id']}' after {len(item_records)}/5 configs: {exc}")
            print(f"!!! Saved {len(all_results)} already-complete item(s) to {RESULTS_PATH}.")
            print("!!! Re-run this script to resume -- completed items will be skipped.")
            return

        all_results.extend(item_records)
        _save_results(all_results)

    elapsed = time.time() - t0
    print(f"Wrote {len(all_results)} records to {RESULTS_PATH}")
    print(f"Total wall-clock time this run: {elapsed:.1f}s (~{elapsed/60:.1f} min)")
    print(f"Rough LLM call count this run: ~{llm_call_estimate} (excludes the one-time knowledge-graph build pass)")


if __name__ == "__main__":
    run()
