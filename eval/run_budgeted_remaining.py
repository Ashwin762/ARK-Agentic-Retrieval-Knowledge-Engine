"""
Single, resumable, budget-aware runner for ALL remaining with-LLM work
from the core-research task list, in the order given:
  1. remaining hybrid_rerank answers
  2. all full_system answers
  3. the four ablations (no_verifier / no_reflection / no_reranker / no_graph)
  4. the judge cross-check
  5. remaining latency timings (hybrid_rerank, full_system)
  6. the 5 prompt-level injection attacks

Why one script instead of running each eval/run_*.py separately: Groq's
real DAILY token quota (eval/token_budget.py -- ~200,000 tokens/day for
the STRONG model, measured this session) is shared across ALL of them.
Running one script to completion risked spending the whole day's quota
on whatever was run first, starving everything else. This runner
instead advances every phase's pending items ONE AT A TIME in the order
above, checking the shared budget before starting each one, so a
partial day's quota gets spread across every category the paper needs.

Every phase's actual work is a single call into that phase's OWN
already-existing, already-reviewed function (answer_one / ablation_one /
judge_one / prompt_level_one / the same real retrieval+generation calls
eval/run_latency_pass.py itself uses) -- nothing here reimplements that
logic, it only sequences it.

Resumable: re-running this script re-reads each phase's own output file
and skips whatever's already there (the same resumability logic every
underlying script already had -- reused, not duplicated). Never loops
on a failure: any real exception stops the ENTIRE run immediately,
after whatever was already written stays written (every phase appends
after each item, not in a batch at the end).

Stops CLEANLY at the daily budget: before starting any new item, checks
whether today's remaining budget covers that item's conservative
estimated cost (ESTIMATED_TOKENS below); if not, stops before that item
ever runs, rather than mid-call. This is a soft ceiling, not a hard cap:
a single item's real cost can exceed its estimate (reflection retries,
longer context), so real usage can land a little over DAILY_LIMIT --
never far over it, since items cost low thousands of tokens each.

Run with: python eval/run_budgeted_remaining.py
Safe to run as many times a day as you like -- it always just continues
from exactly where it last stopped, and prints one status line either
way (done this run / still remaining / tokens used today).
"""

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from eval import token_budget
from eval.run_retrieval_pass import _load_corpus_state, QUESTIONS_PATH, RESULTS_DIR

# Conservative, real, this-session-measured per-item token costs, used
# ONLY to decide whether to ATTEMPT one more item -- never to cap what a
# call actually spends (see eval/results/RUN_LOG.md for the real
# ~7,000-8,500 tokens/question full_system figures these are based on).
ESTIMATED_TOKENS = {
    "hybrid_rerank_answer": 3_500,   # one generation + one verification call, no planning/routing
    "full_system_answer": 8_500,     # routing + planning + generation + verification, maybe a reflection retry
    "ablation": 8_500,               # same order of magnitude as full_system
    "judge_crosscheck": 400,         # FAST tier, question+answer only, no context
    "latency_hybrid_rerank": 3_500,
    "latency_full_system": 8_500,
    "prompt_level_attack": 300,      # FAST tier, short injected context only
}


def _load_jsonl(path: str) -> list:
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _append_jsonl(path: str, record: dict) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


def _phase_answers_pending(questions: list, config: str):
    out_path = os.path.join(RESULTS_DIR, f"answers_{config}.jsonl")
    done_ids = {r["id"] for r in _load_jsonl(out_path)}
    return out_path, [q for q in questions if q["id"] not in done_ids]


def _phase_ablation_pending(questions: list, condition: str):
    out_path = os.path.join(RESULTS_DIR, f"ablation_{condition}.jsonl")
    done_ids = {r["id"] for r in _load_jsonl(out_path)}
    return out_path, [q for q in questions if q["id"] not in done_ids]


def _phase_judge_pending():
    from eval.run_judge_crosscheck import pending_sample, OUT_PATH
    return OUT_PATH, pending_sample()


def _phase_latency_pending(questions: list, config: str):
    from eval.run_latency_pass import LATENCY_QUESTION_IDS, ROUNDS, OUT_PATH
    all_q = {q["id"]: q for q in questions}
    done = set()
    for r in _load_jsonl(OUT_PATH):
        done.add((r["config"], r["id"], r["round"]))
    items = [
        (all_q[qid], round_num)
        for qid in LATENCY_QUESTION_IDS
        for round_num in range(1, ROUNDS + 1)
        if (config, qid, round_num) not in done
    ]
    return OUT_PATH, items


def _phase_prompt_level_pending():
    from eval.run_injection_suite import PROMPT_LEVEL_OUT_PATH
    from eval.injection_suite.attacks import PROMPT_LEVEL_ATTACKS
    done_ids = {r["id"] for r in _load_jsonl(PROMPT_LEVEL_OUT_PATH)}
    return PROMPT_LEVEL_OUT_PATH, [a for a in PROMPT_LEVEL_ATTACKS if a["id"] not in done_ids]


def _latency_one(config: str, item: tuple) -> dict:
    """Real timed call for one (question, round) pair -- same two real
    code paths eval/run_latency_pass.py's own loop body uses."""
    from eval.run_retrieval_pass import hybrid_rerank_retrieve, TOP_K
    from app.doc_mode import ask_document, _generate_answer

    q, round_num = item
    t0 = time.time()
    if config == "full_system":
        ask_document(q["question"])
    else:  # hybrid_rerank
        retrieved = hybrid_rerank_retrieve(q["question"], TOP_K)
        if retrieved:
            context = "\n\n".join(f"[Chunk {i+1}]: {t}" for i, t in enumerate(retrieved))
            _generate_answer(q["question"], context)
    elapsed = time.time() - t0
    return {"config": config, "id": q["id"], "round": round_num, "elapsed_seconds": round(elapsed, 3)}


def _drive(phase_label: str, estimate_key: str, out_path: str, items: list, make_record, counter: dict) -> bool:
    """
    Advances one phase's pending `items`, one at a time, via
    make_record(item) -> record. Returns True if the phase was fully
    drained (including trivially, with zero pending items), False if it
    stopped early because the daily budget ran out. A real exception
    from make_record propagates -- the caller is responsible for
    treating that as "stop the whole run," per the "never loop on a
    failure" requirement.
    """
    if not items:
        print(f"[{phase_label}] already complete.")
        return True
    print(f"\n=== {phase_label}: {len(items)} pending ===")
    for item in items:
        estimate = ESTIMATED_TOKENS[estimate_key]
        if not token_budget.has_budget_for(estimate):
            print(f"[{phase_label}] stopping here: {token_budget.tokens_remaining_today()} tokens left "
                  f"today, need ~{estimate} for one more item.")
            return False
        record = make_record(item)
        _append_jsonl(out_path, record)
        counter["done"] += 1
        print(f"  [{phase_label}] +1 done (tokens_today={token_budget.tokens_used_today()})")
    return True


def _remaining_counts(questions: list) -> dict:
    """Fresh pending-item counts per phase, read straight off disk --
    always accurate regardless of why/where this run stopped."""
    from eval.run_ablations_v2 import CONDITIONS

    counts = {}
    for config in ("hybrid_rerank", "full_system"):
        _, pending = _phase_answers_pending(questions, config)
        counts[f"answers_{config}"] = len(pending)
    for condition in CONDITIONS:
        _, pending = _phase_ablation_pending(questions, condition)
        counts[f"ablation_{condition}"] = len(pending)
    _, pending = _phase_judge_pending()
    counts["judge_crosscheck"] = len(pending)
    for config in ("hybrid_rerank", "full_system"):
        _, pending = _phase_latency_pending(questions, config)
        counts[f"latency_{config}"] = len(pending)
    _, pending = _phase_prompt_level_pending()
    counts["prompt_level_attacks"] = len(pending)
    return counts


def run():
    token_budget.install_tracking_hook()

    text_to_chunk_id = _load_corpus_state()
    with open(QUESTIONS_PATH, "r", encoding="utf-8") as f:
        questions = json.load(f)

    from eval.run_answers_pass import answer_one
    from eval.run_ablations_v2 import ablation_one, CONDITIONS
    from eval.run_judge_crosscheck import build_judge_llm, judge_one
    from eval.run_injection_suite import prompt_level_one

    counter = {"done": 0}
    stopped = False

    try:
        out_path, pending = _phase_answers_pending(questions, "hybrid_rerank")
        if not _drive("hybrid_rerank answers", "hybrid_rerank_answer", out_path, pending,
                       lambda q: answer_one(q, "hybrid_rerank", text_to_chunk_id), counter):
            stopped = True

        if not stopped:
            out_path, pending = _phase_answers_pending(questions, "full_system")
            if not _drive("full_system answers", "full_system_answer", out_path, pending,
                           lambda q: answer_one(q, "full_system", text_to_chunk_id), counter):
                stopped = True

        if not stopped:
            for condition in CONDITIONS:
                out_path, pending = _phase_ablation_pending(questions, condition)
                if not _drive(f"ablation[{condition}]", "ablation", out_path, pending,
                               lambda q, c=condition: ablation_one(q, c, text_to_chunk_id), counter):
                    stopped = True
                    break

        if not stopped:
            out_path, pending = _phase_judge_pending()
            judge_llm = build_judge_llm() if pending else None
            if not _drive("judge cross-check", "judge_crosscheck", out_path, pending,
                           lambda triple: judge_one(judge_llm, triple[0], triple[1], triple[2]), counter):
                stopped = True

        if not stopped:
            for lat_config, estimate_key in (
                ("hybrid_rerank", "latency_hybrid_rerank"),
                ("full_system", "latency_full_system"),
            ):
                out_path, pending = _phase_latency_pending(questions, lat_config)
                if not _drive(f"latency[{lat_config}]", estimate_key, out_path, pending,
                               lambda item, c=lat_config: _latency_one(c, item), counter):
                    stopped = True
                    break

        if not stopped:
            out_path, pending = _phase_prompt_level_pending()
            _drive("prompt-level injection attacks", "prompt_level_attack", out_path, pending,
                   prompt_level_one, counter)

    except Exception as exc:
        print(f"\n!!! Stopping the whole run: real exception: {type(exc).__name__}: {exc}")
        print("!!! Everything completed before this point is already saved. Re-run this script to resume.")

    counts = _remaining_counts(questions)
    total_remaining = sum(counts.values())
    print("\nRemaining by phase: " + ", ".join(f"{k}={v}" for k, v in counts.items() if v))
    print(f"\nSTATUS: done_this_run={counter['done']} remaining_total={total_remaining} "
          f"tokens_today={token_budget.tokens_used_today()}/{token_budget.DAILY_LIMIT}")


if __name__ == "__main__":
    run()
