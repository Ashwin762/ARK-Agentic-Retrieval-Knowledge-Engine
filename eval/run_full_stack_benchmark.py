"""
Runs eval/benchmark.py's 18 real, hand-labeled questions through the 4
retrieval configurations requested for the paper's Results section:
BM25-only, dense-only (FAISS), hybrid (RRF, no rerank), and hybrid +
reranking -- computing Recall@5, Recall@10, MRR via eval/metrics.py's
real, already-unit-tested implementations (tests/test_eval_metrics.py,
21 passing), plus Faithfulness and Answer Relevance via the SAME real
app.evaluator.evaluate_answer() production already uses to compute the
confidence scores shown elsewhere in ARK (app.doc_mode._score_confidence
== mean(faithfulness, relevance, completeness) from this exact function)
-- not a new or reimplemented scoring method.

Reuses, rather than rebuilds:
  - eval/benchmark.py's BENCHMARK (18 hand-curated items, unmodified --
    already within the 15-20 question range asked for, no expansion
    needed)
  - eval/metrics.py's recall_at_k()/mrr() (unmodified, unit-tested)
  - eval/run_ablation.py's bm25_only_retrieve / vector_only_retrieve /
    hybrid_no_rerank_retrieve / hybrid_rerank_retrieve / _build_context /
    _generate_from_chunks (unmodified -- this script's only real addition
    over run_ablation.py is calling evaluate_answer() per config, which
    run_ablation.py only ever does for its separate full_ark config)
  - app.evaluator.evaluate_answer() (unmodified, the real production judge)

Two retrieval depths per config, not one:
  - Recall@10 needs 10 real candidates, so every config retrieves top-10
    (DEEP_K).
  - Generation and evaluate_answer() use only the top-5 slice of that
    SAME ranked list (GEN_K), not a separate top-5 retrieval call --
    matching run_ablation.py's own TOP_K=5 default and production's real
    ask_document() context size, so Faithfulness/Answer Relevance stay
    comparable to the confidence scores already shown elsewhere in this
    project, not inflated by a larger-than-production context window.

out_of_scope items (3 of the 18 -- no gold chunk exists by design, see
eval/benchmark.py's own docstring) are handled the same way eval/
report.py already established (RETRIEVAL_CATEGORIES): EXCLUDED from the
Recall@5/Recall@10/MRR averages computed by eval/report_full_stack.py,
since metrics.py's recall_at_k()/mrr() return 0.0 for an empty gold list
by design -- including them would report a "failure" that isn't a real
retrieval-quality signal. They ARE included in the Faithfulness/Answer
Relevance averages: whether the model stays honestly grounded in (or
declines beyond) whatever context an out-of-scope question happens to
retrieve is a real, meaningful generation-quality signal that recall/MRR
cannot capture for these items.

ISOLATION FROM REAL PROJECT STATE: process_document() writes to
retriever.py's VECTOR_STORE_PATH/CHUNKS_PATH/BM25_PATH and
graph_store.py's GRAPH_STORE_PATH -- real, global, currently-populated
production state (a real live server may have real documents indexed
there right now). run_ablation.py does NOT isolate this -- running it,
or a naive new script, would silently overwrite that real state, the
same class of incident already found and fixed multiple times in this
project's test suite (see tests/test_low_memory_cap.py and friends).
This script redirects those four module-level path globals to
eval/eval_vector_store/ for the duration of the run and restores the
originals in `finally`, so the real project's vector_store/ is never
touched.

KNOWLEDGE-GRAPH BUILD IS SKIPPED FOR THIS BENCHMARK: process_document()
unconditionally calls app.knowledge_graph.build_graph() and build_
citation_graph() (one real LLM call per chunk each, so up to 8 more real
calls per resume for this 4-chunk document) -- confirmed none of the 4
retrieval functions this script uses (bm25_only_retrieve/vector_only_
retrieve/hybrid_no_rerank_retrieve/hybrid_rerank_retrieve, all reused
unmodified from eval/run_ablation.py) ever call expand_query_with_graph()
or otherwise touch doc_mode.document_graph -- that's only read by
_full_ark_retrieval_only()'s full_ark config in run_ablation.py, which
this script does not use. So building it here is pure wasted quota, real
and measured: it was still attempting (and failing) 8 real calls per
resume against an exhausted daily quota before this fix. doc_mode.py
itself is NOT modified (no skip-graph parameter exists there, and this
script doesn't add one) -- instead, doc_mode.build_graph and doc_mode.
build_citation_graph (the names process_document() actually calls,
bound into doc_mode's own module namespace via its `from app.knowledge_
graph import ...`) are monkeypatched to cheap, local, zero-LLM-call
stand-ins returning an empty networkx.Graph() for the duration of
process_document() only, and restored in `finally` -- same "redirect
module-level state, don't rewrite production logic" pattern already used
above for the vector-store path isolation. save_graph() still runs
(it's a local JSON write of the now-empty graph to the isolated eval
store, zero LLM cost) so process_document()'s own control flow is
otherwise untouched.

REAL COST: 4 configs x 18 questions x 2 real Groq calls (one
answer_generation, one verification/evaluate_answer call) = up to 144
real LLM calls, all routed to the STRONG-tier model (openai/gpt-oss-120b
by default -- see app/model_gateway.py's TASK_ROUTING). Both call types
share Groq's real per-key rate limits; live-checked immediately before
this script's first real run: 998/1000 requests remaining, 8000 tokens/
minute. 144 requests is nowhere near the request ceiling, but this
document's ~650-token chunks x up to 5 chunks of context per call can
approach the 8000 TPM ceiling across a burst of calls -- ChatGroq's
client already retries on 429 with backoff by default; this script does
not duplicate that logic, only the same crash-safe incremental-save/
resume pattern run_ablation.py already uses.

Results are written incrementally to eval/full_stack_results.json -- an
item is "done" only once all 4 configs are recorded for it; a partial
item (e.g. crashed mid-way) is redone from scratch on resume, never
duplicated. Delete eval/full_stack_results.json to force a full restart.

Run with: python -m eval.run_full_stack_benchmark
"""

import json
import os
import sys
import time

# The reranker (cross-encoder/ms-marco-MiniLM-L-6-v2) is already cached
# locally (confirmed: loads fine fully offline) -- without this, every
# hybrid_rerank_retrieve() call spends several real seconds retrying a
# HEAD request to huggingface.co that this environment's real DNS cannot
# resolve (confirmed live on this machine: getaddrinfo failed, 5 retries
# with backoff before falling back to cache), which adds up over 4
# configs x 18 questions. Must be set before any import that loads the
# reranker.
os.environ.setdefault("HF_HUB_OFFLINE", "1")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Real LLM answers routinely contain characters outside Windows' default
# console codepage (cp1252) -- a non-breaking hyphen, curly quotes, em
# dashes. Without this, printing a real answer mid-run crashes the whole
# benchmark (confirmed: it did, on this script's own first smoke-test run
# -- same real issue already fixed in ark_demo_script.py).
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import networkx as nx

from app import retriever
from app import graph_store
from app import doc_mode
from app.doc_mode import process_document
from app.evaluator import evaluate_answer

from eval.benchmark import BENCHMARK, BENCHMARK_PDF_PATH
from eval.metrics import recall_at_k, mrr
from eval.run_ablation import (
    bm25_only_retrieve,
    vector_only_retrieve,
    hybrid_no_rerank_retrieve,
    hybrid_rerank_retrieve,
    _build_context,
    _generate_from_chunks,
)

import re
from groq import RateLimitError


def _call_with_retry(fn, *args, max_attempts: int = 6, **kwargs):
    """
    Retries ONLY on a real Groq TPM rate-limit (429) -- confirmed live on
    this script's first full run: 'Rate limit reached ... on tokens per
    minute (TPM): Limit 8000, Used 4108, Requested 3933. Please try again
    in 307.5ms.' ChatGroq's own client did not absorb this itself (it
    propagated as a real groq.RateLimitError), so this wrapper reads the
    real 'try again in <N>ms/s' the error message reports and sleeps that
    long (plus a small safety margin), rather than guessing a fixed
    delay. Falls back to exponential backoff (5s, 10s, 20s, ...) only if
    that substring isn't present. Never retries any other exception --
    a real generation/evaluation failure should still surface immediately,
    not be silently swallowed as if it were a rate limit.
    """
    delay_pattern = re.compile(r"try again in ([\d.]+)(ms|s)", re.IGNORECASE)
    for attempt in range(max_attempts):
        try:
            return fn(*args, **kwargs)
        except RateLimitError as e:
            if attempt == max_attempts - 1:
                raise
            match = delay_pattern.search(str(e))
            if match:
                value, unit = match.groups()
                wait_s = float(value) / 1000.0 if unit.lower() == "ms" else float(value)
                wait_s += 1.0  # safety margin over Groq's own reported minimum
            else:
                wait_s = 5.0 * (2 ** attempt)
            print(f"    (rate limited -- waiting {wait_s:.1f}s before retry {attempt + 2}/{max_attempts}...)")
            time.sleep(wait_s)

RESULTS_PATH = os.path.join(os.path.dirname(__file__), "full_stack_results.json")
_EVAL_STORE_DIR = os.path.join(os.path.dirname(__file__), "eval_vector_store")

DEEP_K = 10  # retrieval depth -- enough real candidates for Recall@10
GEN_K = 5    # generation/evaluation context size, matching production's real TOP_K default

CONFIGS = {
    "bm25_only": bm25_only_retrieve,
    "vector_only": vector_only_retrieve,
    "hybrid_no_rerank": hybrid_no_rerank_retrieve,
    "hybrid_rerank": hybrid_rerank_retrieve,
}
EXPECTED_CONFIGS = set(CONFIGS)


def _load_existing_results() -> list:
    if not os.path.exists(RESULTS_PATH):
        return []
    with open(RESULTS_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def _completed_item_ids(results: list) -> set:
    """Same completeness rule as run_ablation.py's: an item counts as done
    only once every expected config is recorded for it."""
    by_item = {}
    for r in results:
        by_item.setdefault(r["item_id"], set()).add(r["config"])
    return {item_id for item_id, configs in by_item.items() if configs >= EXPECTED_CONFIGS}


def _save_results(results: list) -> None:
    with open(RESULTS_PATH, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)


def _no_llm_graph(chunks: list) -> "nx.Graph":
    """Stand-in for doc_mode.build_graph/build_citation_graph -- see module
    docstring's 'KNOWLEDGE-GRAPH BUILD IS SKIPPED' section for why this is
    safe for this benchmark specifically. Ignores `chunks`, makes no LLM
    call, returns an empty graph with the same real type build_graph()
    itself returns (networkx.Graph)."""
    return nx.Graph()


def run():
    os.makedirs(_EVAL_STORE_DIR, exist_ok=True)

    # ── Isolate this run from the real project's vector_store/ -- see
    # module docstring. Restored in `finally` regardless of outcome. ──
    real_vector_store_path = retriever.VECTOR_STORE_PATH
    real_chunks_path = retriever.CHUNKS_PATH
    real_bm25_path = retriever.BM25_PATH
    real_graph_store_path = graph_store.GRAPH_STORE_PATH

    retriever.VECTOR_STORE_PATH = os.path.join(_EVAL_STORE_DIR, "index.faiss")
    retriever.CHUNKS_PATH = os.path.join(_EVAL_STORE_DIR, "chunks.pkl")
    retriever.BM25_PATH = os.path.join(_EVAL_STORE_DIR, "bm25.pkl")
    graph_store.GRAPH_STORE_PATH = os.path.join(_EVAL_STORE_DIR, "knowledge_graph.json")

    # ── Skip the knowledge-graph build's real LLM calls -- see module
    # docstring's 'KNOWLEDGE-GRAPH BUILD IS SKIPPED' section. Restored in
    # `finally` regardless of outcome, same as the path isolation above. ──
    real_build_graph = doc_mode.build_graph
    real_build_citation_graph = doc_mode.build_citation_graph
    doc_mode.build_graph = _no_llm_graph
    doc_mode.build_citation_graph = _no_llm_graph

    try:
        all_results = _load_existing_results()
        done_ids = _completed_item_ids(all_results)
        if done_ids:
            all_results = [r for r in all_results if r["item_id"] in done_ids]
            print(f"Resuming: {len(done_ids)} item(s) already complete in {RESULTS_PATH}, skipping them.")

        remaining = [item for item in BENCHMARK if item["id"] not in done_ids]
        if not remaining:
            print("All benchmark items already complete. Nothing to do.")
            return

        print(f"Processing benchmark document (isolated store): {BENCHMARK_PDF_PATH}")
        print(f"  -> {_EVAL_STORE_DIR}  (real project vector_store/ is NOT touched)")
        print("  -> knowledge-graph build skipped (unused by these 4 retrieval configs, saves real quota)")
        t0 = time.time()
        process_result = process_document(BENCHMARK_PDF_PATH)
        print(f"Indexed {process_result['chunks']} chunks. ({time.time() - t0:.1f}s)\n")

        llm_call_count = 0

        for item in remaining:
            question = item["question"]
            gold = item["gold_substrings"]
            print(f"=== {item['id']} ({item['category']}): {question}")
            item_records = []

            try:
                for config_name, retrieve_fn in CONFIGS.items():
                    t = time.time()
                    retrieved = retrieve_fn(question, DEEP_K)
                    retrieved_texts = [r["chunk"] for r in retrieved]

                    gen_chunks = retrieved[:GEN_K]
                    answer = _call_with_retry(_generate_from_chunks, question, gen_chunks)
                    if gen_chunks:
                        llm_call_count += 1

                    context = _build_context(gen_chunks) if gen_chunks else ""
                    eval_result = _call_with_retry(evaluate_answer, question, answer, context)
                    llm_call_count += 1
                    scores = eval_result.get("scores", {})

                    record = {
                        "item_id": item["id"],
                        "category": item["category"],
                        "config": config_name,
                        "retrieved_chunks": retrieved_texts,
                        "recall@5": recall_at_k(retrieved_texts, gold, 5),
                        "recall@10": recall_at_k(retrieved_texts, gold, DEEP_K),
                        "mrr": mrr(retrieved_texts, gold),
                        "answer": answer,
                        "faithfulness": scores.get("faithfulness"),
                        "relevance": scores.get("relevance"),
                        "eval_feedback": eval_result.get("feedback"),
                    }
                    item_records.append(record)
                    faith_str = f"{record['faithfulness']:.2f}" if record["faithfulness"] is not None else "n/a"
                    rel_str = f"{record['relevance']:.2f}" if record["relevance"] is not None else "n/a"
                    print(
                        f"    [{config_name:18}] R@5={record['recall@5']:.2f} R@10={record['recall@10']:.2f} "
                        f"MRR={record['mrr']:.2f} Faith={faith_str} Rel={rel_str}  ({time.time() - t:.1f}s)"
                    )

            except Exception as exc:
                _save_results(all_results)
                print(f"\n!!! Failed on item '{item['id']}' after {len(item_records)}/{len(CONFIGS)} configs: {exc}")
                print(f"!!! Saved {len(all_results)} already-complete item(s) to {RESULTS_PATH}.")
                print("!!! Re-run this script to resume -- completed items will be skipped.")
                return

            all_results.extend(item_records)
            _save_results(all_results)
            print()

        elapsed = time.time() - t0
        print(f"Wrote {len(all_results)} records to {RESULTS_PATH}")
        print(f"Total wall-clock time this run: {elapsed:.1f}s (~{elapsed/60:.1f} min)")
        print(f"Real LLM calls made this run: {llm_call_count}")

    finally:
        retriever.VECTOR_STORE_PATH = real_vector_store_path
        retriever.CHUNKS_PATH = real_chunks_path
        retriever.BM25_PATH = real_bm25_path
        graph_store.GRAPH_STORE_PATH = real_graph_store_path
        doc_mode.build_graph = real_build_graph
        doc_mode.build_citation_graph = real_build_citation_graph


if __name__ == "__main__":
    run()
