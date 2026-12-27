"""
Ablation study on the 104-chunk/50-question paper benchmark (NOT the old
single-document eval/benchmark.py + eval/run_ablation.py, which remains
untouched -- see that file's own module docstring). Isolates each of
ARK's four architectural layers by composing the SAME primitive
functions app.doc_mode.ask_document() itself calls -- _classify_query_
type, _plan_sub_questions, expand_query_with_graph, _retrieve_context,
_generate_answer, evaluate_answer, _rewrite_query -- never
reimplementing their logic, exactly the same "call into it, don't
duplicate it" principle eval/run_answers_pass.py's own
_full_system_real_retrieval already uses for the retrieval stage.

Conditions (each disables exactly ONE layer relative to the full,
baseline pipeline -- not a full 2^4 factorial, matching the brief's own
"verifier on/off, reflection on/off, reranker on/off, graph on/off"):
  baseline        -- everything on (reuses eval/results/answers_full_
                     system.jsonl from run_answers_pass.py -- NOT
                     re-run here, to avoid duplicate real LLM spend)
  no_verifier     -- skip evaluate_answer entirely. Reflection cannot
                     trigger either (it is driven BY the verifier's
                     confidence score) -- this coupling is structural,
                     not a separate toggle, and is stated plainly in
                     results rather than faked independent.
  no_reflection   -- verifier runs normally; the one-retry-on-low-
                     confidence step is skipped even when confidence is
                     low.
  no_reranker     -- retrieval uses RRF ranking only, via the EXISTING
                     app.retriever.LOW_MEMORY_MODE code path (already
                     built for low-memory deployments to skip the
                     cross-encoder and carry the RRF score forward under
                     the same "rerank_score" key) -- not a new
                     reimplementation of the merge logic.
  no_graph        -- expand_query_with_graph is never called; retrieval
                     queries are the planner's sub-questions only.

Each condition costs real Groq calls (generation + verification, plus
routing/planning, plus a possible reflection retry) -- same order of
magnitude per question as run_answers_pass.py's full_system config.
Resumable: eval/results/ablation_<condition>.jsonl, one line per
question, skips already-done ids on re-run. Stops cleanly on a rate
limit (never loops), matching every other with-LLM eval script's
behavior.
"""

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app.retriever as retriever_module
from app import doc_mode
from app.doc_mode import (
    _classify_query_type, _plan_sub_questions, _retrieve_context,
    _generate_answer, _rewrite_query, _score_confidence,
    REFLECTION_CONFIDENCE_THRESHOLD,
)
from app.knowledge_graph import expand_query_with_graph
from eval.run_retrieval_pass import _load_corpus_state, _chunk_ids_for, QUESTIONS_PATH, RESULTS_DIR

CONDITIONS = ["no_verifier", "no_reflection", "no_reranker", "no_graph"]

KNOWLEDGE_GAP_PHRASES = ("does not contain", "not enough information", "no information")


def _looks_like_knowledge_gap(answer_text: str) -> bool:
    lowered = (answer_text or "").lower()
    return any(p in lowered for p in KNOWLEDGE_GAP_PHRASES)


def run_pipeline(question: str, condition: str) -> dict:
    """One question through the real pipeline, with exactly ONE layer
    (named by `condition`) disabled relative to the full baseline."""
    use_verifier = condition != "no_verifier"
    use_reflection = condition != "no_reflection" and use_verifier
    use_reranker = condition != "no_reranker"
    use_graph = condition != "no_graph"

    routing = _classify_query_type(question)
    candidate_pool, final_k = routing["candidate_pool"], routing["final_k"]
    sub_questions = _plan_sub_questions(question)

    retrieval_queries = list(sub_questions)
    graph_expanded_entities = []
    if use_graph:
        try:
            graph_expanded_entities = expand_query_with_graph(question, doc_mode.document_graph)
            if graph_expanded_entities:
                retrieval_queries.append("chunks mentioning: " + ", ".join(graph_expanded_entities))
        except Exception:
            graph_expanded_entities = []

    retriever_module.LOW_MEMORY_MODE = not use_reranker
    try:
        results, context = _retrieve_context(retrieval_queries, candidate_pool, final_k)
    finally:
        retriever_module.LOW_MEMORY_MODE = False  # always restore -- never leaks into later calls

    if not results:
        return {
            "answer": "The document does not contain sufficient information on this topic.",
            "retrieved_texts": [], "confidence": None, "reflection_triggered": False,
            "eval": {"faithfulness": None, "relevance": None, "completeness": None},
            "knowledge_gap_flag": True, "graph_expanded_entities": graph_expanded_entities,
        }

    response = _generate_answer(question, context)
    reflection_triggered = False
    eval_result = {"scores": {}}
    confidence = None

    if use_verifier:
        eval_result = doc_mode.evaluate_answer(question, response.content, context)
        confidence = _score_confidence(eval_result)
        if use_reflection and confidence < REFLECTION_CONFIDENCE_THRESHOLD:
            reflection_triggered = True
            rewritten = _rewrite_query(question)
            retry_results, retry_context = _retrieve_context([rewritten], candidate_pool, final_k)
            if retry_results:
                results, context = retry_results, retry_context
                response = _generate_answer(question, context)
                eval_result = doc_mode.evaluate_answer(question, response.content, context)
                confidence = _score_confidence(eval_result)

    scores = eval_result.get("scores", {})
    knowledge_gap_flag = _looks_like_knowledge_gap(response.content) or (confidence is not None and confidence < 0.3)

    return {
        "answer": response.content,
        "retrieved_texts": [r["chunk"] for r in results],
        "confidence": confidence,
        "reflection_triggered": reflection_triggered,
        "eval": {
            "faithfulness": scores.get("faithfulness"),
            "relevance": scores.get("relevance"),
            "completeness": scores.get("completeness"),
        },
        "knowledge_gap_flag": knowledge_gap_flag,
        "graph_expanded_entities": graph_expanded_entities,
    }


def _load_jsonl(path: str) -> list:
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _append_jsonl(path: str, record: dict) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


def ablation_one(q: dict, condition: str, text_to_chunk_id: dict) -> dict:
    """One question, one condition, via run_pipeline() -- factored out of
    run()'s loop so eval/run_budgeted_remaining.py can drive the same
    per-question work one item at a time between budget checks."""
    result = run_pipeline(q["question"], condition)
    retrieved_chunk_ids = _chunk_ids_for(result["retrieved_texts"], text_to_chunk_id)
    return {
        "id": q["id"], "category": q["category"], "condition": condition,
        "question": q["question"], "gold_chunk_ids": q["gold_chunk_ids"],
        "retrieved_chunk_ids": retrieved_chunk_ids,
        "answer": result["answer"], "eval": result["eval"],
        "knowledge_gap_flag": result["knowledge_gap_flag"],
        "confidence": result["confidence"],
        "reflection_triggered": result["reflection_triggered"],
    }


def run():
    os.makedirs(RESULTS_DIR, exist_ok=True)
    text_to_chunk_id = _load_corpus_state()
    print(f"Corpus loaded: graph {doc_mode.document_graph.number_of_nodes()} nodes/"
          f"{doc_mode.document_graph.number_of_edges()} edges.")

    with open(QUESTIONS_PATH, "r", encoding="utf-8") as f:
        questions = json.load(f)

    for condition in CONDITIONS:
        out_path = os.path.join(RESULTS_DIR, f"ablation_{condition}.jsonl")
        done_ids = {r["id"] for r in _load_jsonl(out_path)}
        remaining = [q for q in questions if q["id"] not in done_ids]
        if not remaining:
            print(f"[{condition}] already complete ({len(done_ids)} questions). Skipping.")
            continue
        print(f"\n=== Condition: {condition} ({len(remaining)} questions remaining of {len(questions)}) ===")

        for q in remaining:
            t0 = time.time()
            try:
                record = ablation_one(q, condition, text_to_chunk_id)
                record["elapsed_seconds"] = round(time.time() - t0, 3)
                _append_jsonl(out_path, record)
                print(f"  [{q['id']:16}] ({q['category']:13}) {record['elapsed_seconds']:6.2f}s conf={record['confidence']}")
            except Exception as exc:
                print(f"\n!!! FAILED on '{q['id']}' / condition '{condition}' after {time.time()-t0:.1f}s: {exc}")
                print(f"!!! Progress saved in {out_path}. Re-run this script to resume.")
                return

    print("\nAblation pass complete.")


if __name__ == "__main__":
    run()
