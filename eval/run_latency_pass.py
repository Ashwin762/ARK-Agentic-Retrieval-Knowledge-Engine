"""
Latency pass: runs each of the 5 configurations 3 times each on a fixed
10-question subset (3 factual, 3 comparative, 2 multi_hop, 2
unanswerable -- chosen for category coverage, not cherry-picked for
speed), recording real wall-clock time per call. eval/compute_summary.py
computes median and p95 per config from these raw timings -- never a
single run.

Resumable: each (config, question_id, round) triple already present in
eval/results/latency_raw.jsonl is skipped on re-run.
"""

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from eval.run_retrieval_pass import (
    _load_corpus_state, bm25_only_retrieve, dense_only_retrieve,
    hybrid_rrf_retrieve, hybrid_rerank_retrieve,
    TOP_K, EVAL_DIR, QUESTIONS_PATH,
)
from app.doc_mode import ask_document, _generate_answer

RESULTS_DIR = os.path.join(EVAL_DIR, "results")
OUT_PATH = os.path.join(RESULTS_DIR, "latency_raw.jsonl")
ROUNDS = 3

# Timed configs: the real pipelines, not eval/run_retrieval_pass.py's
# zero-LLM full_system_retrieval_approx -- latency must reflect what the
# real system actually costs, including its real LLM calls.
CONFIGS = ["bm25_only", "dense_only", "hybrid_rrf", "hybrid_rerank", "full_system"]

# Fixed subset, chosen for category coverage (not for speed) -- same ids
# every time this is read, so re-runs target the identical question set.
LATENCY_QUESTION_IDS = [
    "factual_1", "factual_7", "factual_17",
    "comparative_2", "comparative_4", "comparative_9",
    "multi_hop_1", "multi_hop_8",
    "unanswerable_2", "unanswerable_4",
]


def _load_existing() -> set:
    if not os.path.exists(OUT_PATH):
        return set()
    done = set()
    with open(OUT_PATH, "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                r = json.loads(line)
                done.add((r["config"], r["id"], r["round"]))
    return done


def _append(record: dict) -> None:
    with open(OUT_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


def run():
    os.makedirs(RESULTS_DIR, exist_ok=True)
    _load_corpus_state()

    with open(QUESTIONS_PATH, "r", encoding="utf-8") as f:
        all_questions = {q["id"]: q for q in json.load(f)}
    questions = [all_questions[qid] for qid in LATENCY_QUESTION_IDS]

    retrieve_fns = {
        "bm25_only": bm25_only_retrieve,
        "dense_only": dense_only_retrieve,
        "hybrid_rrf": hybrid_rrf_retrieve,
        "hybrid_rerank": hybrid_rerank_retrieve,
    }

    done = _load_existing()
    print(f"Latency pass: {len(questions)} questions x {len(CONFIGS)} configs x {ROUNDS} rounds "
          f"= {len(questions) * len(CONFIGS) * ROUNDS} total timed calls ({len(done)} already done).")

    for config in CONFIGS:
        for q in questions:
            for round_num in range(1, ROUNDS + 1):
                key = (config, q["id"], round_num)
                if key in done:
                    continue
                t0 = time.time()
                try:
                    if config == "full_system":
                        ask_document(q["question"])
                    elif config == "hybrid_rerank":
                        retrieved = retrieve_fns[config](q["question"], TOP_K)
                        if retrieved:
                            context = "\n\n".join(f"[Chunk {i+1}]: {t}" for i, t in enumerate(retrieved))
                            _generate_answer(q["question"], context)
                    else:
                        retrieve_fns[config](q["question"], TOP_K)
                    elapsed = time.time() - t0
                    _append({"config": config, "id": q["id"], "round": round_num, "elapsed_seconds": round(elapsed, 3)})
                    print(f"  [{config:14}] {q['id']:16} round {round_num}: {elapsed:.2f}s")
                except Exception as exc:
                    print(f"\n!!! FAILED on config='{config}' id='{q['id']}' round={round_num}: {exc}")
                    print(f"!!! Progress saved in {OUT_PATH}. Re-run this script to resume.")
                    return

    print("\nLatency pass complete.")


if __name__ == "__main__":
    run()
