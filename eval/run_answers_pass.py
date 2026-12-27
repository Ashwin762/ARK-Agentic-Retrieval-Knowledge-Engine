"""
WITH-LLM PASS (Part B.2 of the runner split) -- NOT RUN YET. Written and
resumable; waits for the Groq daily quota to reset (see eval/results/
RUN_LOG.md for the real 429 that blocked the previous combined run).

Computes, for hybrid_rerank and full_system (configs 1-3 are retrieval-
only and already have real numbers from eval/run_retrieval_pass.py):
  - A real generated answer per question.
  - faithfulness / relevance / completeness via the system's own
    verifier (app.evaluator.evaluate_answer).
  - unsupported-answer-rate input data (knowledge_gap_flag per question).
  - full_system uses the REAL app.doc_mode.ask_document() -- real
    adaptive routing, real planner, real graph expansion, real
    reflection retry on low confidence. This is NOT the zero-LLM
    approximation eval/run_retrieval_pass.py's full_system_retrieval_
    approx config uses -- this pass produces the TRUE full_system
    number; the two are reported separately in results, never merged.

Also recomputes retrieved_chunk_ids for hybrid_rerank/full_system here
(not reused from the retrieval-only pass) because full_system's REAL
retrieval (with real routing/planning) can differ question-by-question
from the zero-LLM approximation -- these retrieval metrics, not the
approximation's, are the ones that belong in the final paper table for
full_system.

Results: eval/results/answers_<config>.jsonl, one line per question,
appended as each completes. Resumable: a question_id already present
is skipped on re-run. On a Groq rate-limit failure, saves progress and
exits cleanly (same pattern as the removed eval/run_main_pass.py).

Run with: python eval/run_answers_pass.py
(Do this only once the Groq daily quota has actually reset.)
"""

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from eval.run_retrieval_pass import (
    _load_corpus_state, _chunk_ids_for, hybrid_rerank_retrieve, TOP_K,
    EVAL_DIR, CORPUS_DIR, QUESTIONS_PATH,
)
from app import doc_mode
from app.doc_mode import ask_document, _generate_answer, _classify_query_type, _plan_sub_questions, _retrieve_context
from app.knowledge_graph import expand_query_with_graph
from app.evaluator import evaluate_answer

RESULTS_DIR = os.path.join(EVAL_DIR, "results")
CONFIGS = ["hybrid_rerank", "full_system"]

KNOWLEDGE_GAP_PHRASES = ("does not contain", "not enough information", "no information")


def _looks_like_knowledge_gap(answer_text: str) -> bool:
    lowered = (answer_text or "").lower()
    return any(p in lowered for p in KNOWLEDGE_GAP_PHRASES)


def _full_system_real_retrieval(question: str) -> list:
    """The REAL full_system retrieval stage -- real routing, real
    planning, real graph expansion. Same technique the removed run_
    main_pass.py used (and the original eval/run_ablation.py before
    it) to get the full, untruncated chunk list for fair metrics."""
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
    return [r["chunk"] for r in results]


def _load_jsonl(path: str) -> list:
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _append_jsonl(path: str, record: dict) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


def answer_one(q: dict, config: str, text_to_chunk_id: dict) -> dict:
    """
    One question, one config, through the real pipeline -- factored out
    of run()'s loop so eval/run_budgeted_remaining.py can drive the same
    per-question work one item at a time (checking the token budget
    between items) without duplicating this logic. Raises on failure
    (same real exceptions run() used to catch itself); callers decide
    what "stop cleanly" means for their own loop.
    """
    question_text = q["question"]
    if config == "full_system":
        retrieved_texts = _full_system_real_retrieval(question_text)

        captured_evals = []
        real_evaluate_answer = doc_mode.evaluate_answer

        def _spy_evaluate_answer(*a, **k):
            result = real_evaluate_answer(*a, **k)
            captured_evals.append(result)
            return result

        doc_mode.evaluate_answer = _spy_evaluate_answer
        try:
            real = ask_document(question_text)
        finally:
            doc_mode.evaluate_answer = real_evaluate_answer

        answer = real["answer"]
        last_scores = captured_evals[-1].get("scores", {}) if captured_evals else {}
        eval_result = {
            "faithfulness": last_scores.get("faithfulness"),
            "relevance": last_scores.get("relevance"),
            "completeness": last_scores.get("completeness"),
            "verifier_confidence": real["confidence"],
            "knowledge_gap_flag": real["knowledge_gap"],
            "reflection_triggered": real["reflection_triggered"],
            "graph_expanded_entities": real["graph_expanded_entities"],
            "query_type": real["query_type"],
        }
    else:  # hybrid_rerank
        retrieved_texts = hybrid_rerank_retrieve(question_text, TOP_K)
        if retrieved_texts:
            context = "\n\n".join(f"[Chunk {i+1}]: {t}" for i, t in enumerate(retrieved_texts))
            response = _generate_answer(question_text, context)
            answer = response.content
            ev = evaluate_answer(question_text, answer, context)
            scores = ev.get("scores", {})
            eval_result = {
                "faithfulness": scores.get("faithfulness"),
                "relevance": scores.get("relevance"),
                "completeness": scores.get("completeness"),
                "verifier_confidence": scores.get("overall"),
                "knowledge_gap_flag": _looks_like_knowledge_gap(answer),
            }
        else:
            answer = "The document does not contain sufficient information on this topic."
            eval_result = {"faithfulness": None, "relevance": None, "completeness": None,
                            "verifier_confidence": None, "knowledge_gap_flag": True}

    retrieved_chunk_ids = _chunk_ids_for(retrieved_texts, text_to_chunk_id)
    return {
        "id": q["id"], "category": q["category"], "config": config,
        "question": question_text, "gold_chunk_ids": q["gold_chunk_ids"],
        "retrieved_chunk_ids": retrieved_chunk_ids,
        "answer": answer, "eval": eval_result,
    }


def run():
    os.makedirs(RESULTS_DIR, exist_ok=True)
    text_to_chunk_id = _load_corpus_state()
    print(f"Corpus loaded: graph {doc_mode.document_graph.number_of_nodes()} nodes/"
          f"{doc_mode.document_graph.number_of_edges()} edges.")

    with open(QUESTIONS_PATH, "r", encoding="utf-8") as f:
        questions = json.load(f)

    for config in CONFIGS:
        out_path = os.path.join(RESULTS_DIR, f"answers_{config}.jsonl")
        done_ids = {r["id"] for r in _load_jsonl(out_path)}
        remaining = [q for q in questions if q["id"] not in done_ids]
        if not remaining:
            print(f"[{config}] already complete ({len(done_ids)} questions). Skipping.")
            continue
        print(f"\n=== Config: {config} ({len(remaining)} questions remaining of {len(questions)}) ===")

        for q in remaining:
            t0 = time.time()
            try:
                record = answer_one(q, config, text_to_chunk_id)
                record["elapsed_seconds"] = round(time.time() - t0, 3)
                _append_jsonl(out_path, record)
                print(f"  [{q['id']:16}] ({q['category']:13}) {record['elapsed_seconds']:6.2f}s "
                      f"conf={record['eval'].get('verifier_confidence')}")

            except Exception as exc:
                print(f"\n!!! FAILED on '{q['id']}' / config '{config}' after {time.time()-t0:.1f}s: {exc}")
                print(f"!!! Progress saved in {out_path}. Re-run this script to resume.")
                return

    print("\nWith-LLM answers pass complete.")


if __name__ == "__main__":
    run()
