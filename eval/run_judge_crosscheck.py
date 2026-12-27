"""
Judge-bias cross-check: re-scores a random 15-question sample of
hybrid_rerank and full_system's ALREADY-GENERATED answers (from
eval/results/raw_<config>.jsonl -- never regenerated here, so this
costs no new generation calls) using a SECOND, genuinely different
model as judge, with the same 3-criteria rubric as app.evaluator.
evaluate_answer.

Main verifier model (app.evaluator.evaluate_answer, via app.model_
gateway's "verification" task type): openai/gpt-oss-120b (the STRONG
tier model -- see app/model_gateway.py's GroqProvider._strong_model).

Second judge model, used ONLY here, instantiated directly via
langchain_groq.ChatGroq (bypassing app.model_gateway's task-type
routing, which has no direct model-override parameter): openai/gpt-
oss-20b (the FAST tier model -- a genuinely different checkpoint, not
just a second call to the same model). This is a real, named model
difference, not a simulated one -- see RUN_LOG.md for why this
specific model was chosen (it's the other model ARK's own gateway
already uses, so "a different model" doesn't require a new API key or
provider).

Sampling uses a fixed random seed so the same 15 questions are chosen
on every run (reproducible, not re-randomized each time this is run).

Writes eval/results/judge_crosscheck.jsonl: one line per sampled
(config, question) pair, with BOTH the original verifier's scores
(read back from raw_<config>.jsonl) and the second judge's fresh
scores, side by side.
"""

import json
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from eval.run_retrieval_pass import EVAL_DIR

RESULTS_DIR = os.path.join(EVAL_DIR, "results")
OUT_PATH = os.path.join(RESULTS_DIR, "judge_crosscheck.jsonl")
SAMPLE_SIZE = 15
RANDOM_SEED = 42
SECOND_JUDGE_MODEL = "openai/gpt-oss-20b"

JUDGE_PROMPT_TEMPLATE = """You are an evaluation system. Score the following answer.

Question: {question}

Answer Given: {answer}

Score the answer on these criteria (each 0.0 to 1.0):
1. Faithfulness: Is the answer plausible and internally consistent (no self-contradictions or fabricated specifics)?
2. Relevance: Does the answer actually address the question?
3. Completeness: Does the answer cover all aspects of the question?

Respond in EXACTLY this format:
FAITHFULNESS: [score]
RELEVANCE: [score]
COMPLETENESS: [score]
OVERALL: [average score]"""


def _load_jsonl(path: str) -> list:
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _parse_scores(content: str) -> dict:
    scores = {}
    for line in content.strip().splitlines():
        for key in ("FAITHFULNESS", "RELEVANCE", "COMPLETENESS", "OVERALL"):
            if f"{key}:" in line:
                try:
                    scores[key.lower()] = float(line.split(":", 1)[1].strip())
                except ValueError:
                    pass
    return scores


def build_judge_llm():
    from langchain_groq import ChatGroq

    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        raise RuntimeError("GROQ_API_KEY is not set -- cannot run the second judge.")
    # max_tokens is a cost safety-valve, not a quality cap -- see
    # app.evaluator.evaluate_answer's identical reasoning. Real output is
    # 4 short lines.
    return ChatGroq(api_key=api_key, model_name=SECOND_JUDGE_MODEL, temperature=0.0, max_tokens=768)


def pending_sample() -> list:
    """(config, qid, record) triples still needing a second-judge score,
    restricted to the same fixed, reproducible SAMPLE_SIZE draw every
    run() has always used. Factored out so eval/run_budgeted_remaining.py
    can drive this one pair at a time between budget checks."""
    hybrid_records = {r["id"]: r for r in _load_jsonl(os.path.join(RESULTS_DIR, "answers_hybrid_rerank.jsonl"))}
    full_records = {r["id"]: r for r in _load_jsonl(os.path.join(RESULTS_DIR, "answers_full_system.jsonl"))}

    candidates = [("hybrid_rerank", qid, r) for qid, r in hybrid_records.items() if r.get("answer")] + \
                 [("full_system", qid, r) for qid, r in full_records.items() if r.get("answer")]

    if len(candidates) < SAMPLE_SIZE:
        print(f"WARNING: only {len(candidates)} answered (config, question) pairs available -- "
              f"need both answers_hybrid_rerank.jsonl and answers_full_system.jsonl fully populated "
              f"(run eval/run_answers_pass.py first). Sampling all {len(candidates)} available.")
        sample = candidates
    else:
        rng = random.Random(RANDOM_SEED)
        sample = rng.sample(candidates, SAMPLE_SIZE)

    done_keys = {(r["config"], r["id"]) for r in _load_jsonl(OUT_PATH)}
    return [(config, qid, record) for config, qid, record in sample if (config, qid) not in done_keys]


def judge_one(judge_llm, config: str, qid: str, record: dict) -> dict:
    """One real second-judge call for one already-generated answer."""
    from langchain_core.messages import SystemMessage, HumanMessage

    prompt = JUDGE_PROMPT_TEMPLATE.format(question=record["question"], answer=record["answer"])
    response = judge_llm.invoke([
        SystemMessage(content="You are a precise evaluation system. Only respond in the exact format requested."),
        HumanMessage(content=prompt),
    ])
    second_judge_scores = _parse_scores(response.content)

    original_eval = record.get("eval") or {}
    return {
        "config": config,
        "id": qid,
        "category": record["category"],
        "question": record["question"],
        "answer": record["answer"],
        "original_verifier_model": "openai/gpt-oss-120b",
        "original_scores": {
            "faithfulness": original_eval.get("faithfulness"),
            "relevance": original_eval.get("relevance"),
            "completeness": original_eval.get("completeness"),
        },
        "second_judge_model": SECOND_JUDGE_MODEL,
        "second_judge_scores": {
            "faithfulness": second_judge_scores.get("faithfulness"),
            "relevance": second_judge_scores.get("relevance"),
            "completeness": second_judge_scores.get("completeness"),
        },
    }


def run():
    judge_llm = build_judge_llm()
    sample = pending_sample()
    print(f"Judge cross-check: {len(sample)} pairs remaining.")

    for config, qid, record in sample:
        try:
            out_record = judge_one(judge_llm, config, qid, record)
        except Exception as exc:
            print(f"  !!! second-judge call failed for {config}/{qid}: {exc}")
            continue
        with open(OUT_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(out_record) + "\n")
        print(f"  [{config:14}] {qid:16} original={out_record['original_scores']} "
              f"second_judge={out_record['second_judge_scores']}")

    print("\nJudge cross-check complete.")


if __name__ == "__main__":
    run()
