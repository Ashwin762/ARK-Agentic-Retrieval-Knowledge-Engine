"""
Reads every real result file in eval/results/ and computes the final
aggregate metrics -- nothing here is estimated or invented; every number
is a real mean/median/p95 over real per-question records already
written to disk by eval/run_retrieval_pass.py (retrieval metrics, no
LLM calls) and, once run, eval/run_answers_pass.py (answer quality,
with-LLM) / eval/run_latency_pass.py / eval/run_judge_crosscheck.py.

Writes:
  eval/results/summary.csv   -- configuration x metric, with category breakdown
  eval/results/summary.md    -- same, as a readable Markdown table
  eval/results/paper_table.md -- Table 4 subset (Recall@5, NDCG@5,
                                  Faithfulness, Unsupported rate), copied
                                  exactly from summary.csv's numbers

Safe to re-run any time -- purely a read+aggregate step, makes no API
calls, writes no raw data. Missing with-LLM files simply show as `None`
in the output (never estimated to fill the gap).
"""

import csv
import json
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from eval.metrics_chunk_ids import recall_at_k, ndcg_at_k, mrr

EVAL_DIR = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.path.join(EVAL_DIR, "results")
QUESTIONS_PATH = os.path.join(EVAL_DIR, "questions.json")
TOP_K = 5


def _verification_status() -> dict:
    """Reads questions.json's human_verified flags fresh every call (never
    cached) so this always reflects the current state of the file, not a
    stale snapshot from whenever compute_summary.py was last run."""
    with open(QUESTIONS_PATH, "r", encoding="utf-8") as f:
        questions = json.load(f)
    verified_ids = {q["id"] for q in questions if q["human_verified"]}
    return {"total": len(questions), "verified": len(verified_ids), "verified_ids": verified_ids}


def _filter_to_verified(records: list, verified_ids: set) -> list:
    return [r for r in records if r["id"] in verified_ids]

# display_name -> retrieval file's config name. full_system's retrieval
# number here is the explicitly-labeled zero-LLM APPROXIMATION (see
# eval/run_retrieval_pass.py's module docstring) -- NOT the real full_
# system pipeline, which needs eval/run_answers_pass.py (with-LLM) to
# produce. Both are shown, never merged into one row.
RETRIEVAL_CONFIGS = [
    ("bm25_only", "bm25_only"),
    ("dense_only", "dense_only"),
    ("hybrid_rrf", "hybrid_rrf"),
    ("hybrid_rerank", "hybrid_rerank"),
    ("full_system_retrieval_approx (zero-LLM approximation, NOT the real full_system)", "full_system_retrieval_approx"),
    ("adaptive_router (explainable lexical/dense-weighted fusion -- see eval/run_adaptive_router.py)", "adaptive_router"),
    ("adaptive_router_hard (lexical-heavy -> pure BM25, else hybrid_rrf)", "adaptive_router_hard"),
]
ANSWER_CONFIGS = ["hybrid_rerank", "full_system"]  # from run_answers_pass.py, with-LLM
CATEGORIES = ["factual", "comparative", "multi_hop"]  # retrieval metrics: answerable only


def _load_jsonl(path: str) -> list:
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _mean(values: list):
    vals = [v for v in values if v is not None]
    return round(statistics.mean(vals), 4) if vals else None


def _median(values: list):
    return round(statistics.median(values), 3) if values else None


def _fmt(v):
    """Display helper: None (not yet measured, whether because the config
    has no answer_summary entry at all or because it does but every value
    in it is None) always renders as '--', never a literal 'None'."""
    return "--" if v is None else v


def _p95(values: list):
    if not values:
        return None
    s = sorted(values)
    idx = min(len(s) - 1, int(round(0.95 * (len(s) - 1))))
    return round(s[idx], 3)


def compute_retrieval_metrics(records: list) -> dict:
    """records: all retrieval_<config>.jsonl (or answers_<config>.jsonl)
    rows for ONE config. Returns {overall: {...}, by_category: {cat: {...}}}
    -- answerable questions only."""
    answerable = [r for r in records if r["category"] != "unanswerable"]

    def _agg(rows):
        recalls, ndcgs, mrrs = [], [], []
        for r in rows:
            gold = r["gold_chunk_ids"]
            retrieved = r["retrieved_chunk_ids"]
            recalls.append(recall_at_k(retrieved, gold, TOP_K))
            ndcgs.append(ndcg_at_k(retrieved, gold, TOP_K))
            mrrs.append(mrr(retrieved, gold))
        return {
            "n": len(rows),
            "recall@5": _mean(recalls),
            "ndcg@5": _mean(ndcgs),
            "mrr": _mean(mrrs),
        }

    out = {"overall": _agg(answerable), "by_category": {}}
    for cat in CATEGORIES:
        rows = [r for r in answerable if r["category"] == cat]
        out["by_category"][cat] = _agg(rows)
    return out


def compute_answer_quality(records: list) -> dict:
    faithfulness = [r["eval"]["faithfulness"] for r in records if r.get("eval")]
    relevance = [r["eval"]["relevance"] for r in records if r.get("eval")]
    completeness = [r["eval"]["completeness"] for r in records if r.get("eval")]
    return {
        "faithfulness": _mean(faithfulness),
        "relevance": _mean(relevance),
        "completeness": _mean(completeness),
    }


def compute_unsupported_rate(records: list) -> dict:
    unanswerable = [r for r in records if r["category"] == "unanswerable"]
    if not unanswerable:
        return {"n": 0, "unsupported_answer_rate": None}
    confident_wrong = sum(1 for r in unanswerable if r.get("eval") and r["eval"].get("knowledge_gap_flag") is False)
    return {"n": len(unanswerable), "unsupported_answer_rate": round(confident_wrong / len(unanswerable), 4)}


def compute_latency(latency_records: list) -> dict:
    out = {}
    for config in ["bm25_only", "dense_only", "hybrid_rrf", "hybrid_rerank", "full_system"]:
        vals = [r["elapsed_seconds"] for r in latency_records if r["config"] == config]
        out[config] = {"n": len(vals), "median_s": _median(vals), "p95_s": _p95(vals)}
    return out


def main():
    verified_only = "--verified-only" in sys.argv
    verification = _verification_status()

    retrieval_data = {display: _load_jsonl(os.path.join(RESULTS_DIR, f"retrieval_{file_cfg}.jsonl"))
                      for display, file_cfg in RETRIEVAL_CONFIGS}
    answer_data = {c: _load_jsonl(os.path.join(RESULTS_DIR, f"answers_{c}.jsonl")) for c in ANSWER_CONFIGS}
    latency_records = _load_jsonl(os.path.join(RESULTS_DIR, "latency_raw.jsonl"))
    judge_records = _load_jsonl(os.path.join(RESULTS_DIR, "judge_crosscheck.jsonl"))

    if verified_only:
        verified_ids = verification["verified_ids"]
        retrieval_data = {k: _filter_to_verified(v, verified_ids) for k, v in retrieval_data.items()}
        answer_data = {k: _filter_to_verified(v, verified_ids) for k, v in answer_data.items()}
        print(f"--verified-only: restricting to {len(verified_ids)} / {verification['total']} "
              f"human-verified questions (see eval/labeling_review.html).")
    else:
        print(f"NOTE: {verification['verified']} / {verification['total']} questions are human-verified "
              f"so far. Numbers below include UNVERIFIED gold labels. Re-run with --verified-only once "
              f"review is complete (see eval/labeling_review.html + eval/apply_labeling_review.py) for a "
              f"figure that only reflects reviewed labels.")

    retrieval_summary = {display: compute_retrieval_metrics(records) for display, records in retrieval_data.items()}
    answer_summary = {c: {"quality": compute_answer_quality(r), "unsupported": compute_unsupported_rate(r), "n": len(r)}
                       for c, r in answer_data.items()}
    latency = compute_latency(latency_records)

    suffix = "_verified_only" if verified_only else ""

    # ── summary.csv ──────────────────────────────────────────────────
    csv_path = os.path.join(RESULTS_DIR, f"summary{suffix}.csv")
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["config", "category", "n", "recall@5", "ndcg@5", "mrr",
                    "faithfulness", "relevance", "completeness",
                    "unsupported_answer_rate", "latency_median_s", "latency_p95_s"])
        for display, _ in RETRIEVAL_CONFIGS:
            ret = retrieval_summary[display]["overall"]
            base_name = display.split(" ")[0]
            aq = answer_summary.get(base_name, {}).get("quality", {})
            unsup = answer_summary.get(base_name, {}).get("unsupported", {})
            lat = latency.get(base_name, {})
            w.writerow([display, "overall", ret["n"], ret["recall@5"], ret["ndcg@5"], ret["mrr"],
                        aq.get("faithfulness"), aq.get("relevance"), aq.get("completeness"),
                        unsup.get("unsupported_answer_rate"), lat.get("median_s"), lat.get("p95_s")])
            for cat in CATEGORIES:
                ret_cat = retrieval_summary[display]["by_category"][cat]
                w.writerow([display, cat, ret_cat["n"], ret_cat["recall@5"], ret_cat["ndcg@5"], ret_cat["mrr"],
                            "", "", "", "", "", ""])
        # Real full_system (with-LLM), once it exists -- a SEPARATE row, never merged with the approximation above.
        if answer_data.get("full_system"):
            ret = compute_retrieval_metrics(answer_data["full_system"])["overall"]
            aq = answer_summary["full_system"]["quality"]
            unsup = answer_summary["full_system"]["unsupported"]
            lat = latency.get("full_system", {})
            w.writerow(["full_system (REAL, with-LLM)", "overall", ret["n"], ret["recall@5"], ret["ndcg@5"], ret["mrr"],
                        aq.get("faithfulness"), aq.get("relevance"), aq.get("completeness"),
                        unsup.get("unsupported_answer_rate"), lat.get("median_s"), lat.get("p95_s")])
    print(f"Wrote {csv_path}")

    # ── summary.md ───────────────────────────────────────────────────
    md_path = os.path.join(RESULTS_DIR, f"summary{suffix}.md")
    title_suffix = " (human-verified labels only)" if verified_only else ""
    verif_line = (
        f"**Restricted to {len(verification['verified_ids'])} / {verification['total']} human-verified "
        f"questions.** See eval/labeling_review.html." if verified_only else
        f"**{verification['verified']} / {verification['total']} questions are human-verified so far "
        f"-- numbers below include unverified gold labels.** Re-run `python eval/compute_summary.py "
        f"--verified-only` once review is complete for a figure restricted to reviewed labels."
    )
    lines = [f"# ARK Retrieval Benchmark -- Summary{title_suffix}", "", verif_line, "",
             "## Overall (answerable questions only for retrieval metrics)", "",
             "Faithfulness/Relevance/Completeness/Unsupported-rate/Latency are `--` until "
             "eval/run_answers_pass.py (with-LLM, not yet run -- see RUN_LOG.md) completes.", ""]
    lines.append("| Config | N | Recall@5 | NDCG@5 | MRR | Faithfulness | Relevance | Completeness | Unsupported rate | Latency median (s) | Latency p95 (s) |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|")
    for display, _ in RETRIEVAL_CONFIGS:
        ret = retrieval_summary[display]["overall"]
        base_name = display.split(" ")[0]
        aq = answer_summary.get(base_name, {}).get("quality", {})
        unsup = answer_summary.get(base_name, {}).get("unsupported", {})
        lat = latency.get(base_name, {})
        lines.append(f"| {display} | {ret['n']} | {ret['recall@5']} | {ret['ndcg@5']} | {ret['mrr']} | "
                     f"{_fmt(aq.get('faithfulness'))} | {_fmt(aq.get('relevance'))} | {_fmt(aq.get('completeness'))} | "
                     f"{_fmt(unsup.get('unsupported_answer_rate'))} | {_fmt(lat.get('median_s'))} | {_fmt(lat.get('p95_s'))} |")
    if answer_data.get("full_system"):
        ret = compute_retrieval_metrics(answer_data["full_system"])["overall"]
        aq = answer_summary["full_system"]["quality"]
        unsup = answer_summary["full_system"]["unsupported"]
        lat = latency.get("full_system", {})
        lines.append(f"| full_system (REAL, with-LLM) | {ret['n']} | {ret['recall@5']} | {ret['ndcg@5']} | {ret['mrr']} | "
                     f"{_fmt(aq.get('faithfulness'))} | {_fmt(aq.get('relevance'))} | {_fmt(aq.get('completeness'))} | "
                     f"{_fmt(unsup.get('unsupported_answer_rate'))} | {_fmt(lat.get('median_s'))} | {_fmt(lat.get('p95_s'))} |")
    lines.append("")
    lines.append("## By category (retrieval metrics)")
    lines.append("")
    lines.append("| Config | Category | N | Recall@5 | NDCG@5 | MRR |")
    lines.append("|---|---|---|---|---|---|")
    for display, _ in RETRIEVAL_CONFIGS:
        for cat in CATEGORIES:
            ret_cat = retrieval_summary[display]["by_category"][cat]
            lines.append(f"| {display} | {cat} | {ret_cat['n']} | {ret_cat['recall@5']} | {ret_cat['ndcg@5']} | {ret_cat['mrr']} |")
    lines.append("")

    if judge_records:
        lines.append("## Judge-bias cross-check (15-question sample, second model)")
        lines.append("")
        lines.append(f"Main verifier: `{judge_records[0]['original_verifier_model']}`. Second judge: `{judge_records[0]['second_judge_model']}`.")
        lines.append("")
        lines.append("| Config | Question | Original faithfulness | 2nd-judge faithfulness | Original relevance | 2nd-judge relevance |")
        lines.append("|---|---|---|---|---|---|")
        for r in judge_records:
            lines.append(f"| {r['config']} | {r['id']} | {r['original_scores']['faithfulness']} | {r['second_judge_scores']['faithfulness']} | "
                         f"{r['original_scores']['relevance']} | {r['second_judge_scores']['relevance']} |")
        lines.append("")

    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"Wrote {md_path}")

    # ── paper_table.md (Table 4) ─────────────────────────────────────
    paper_path = os.path.join(RESULTS_DIR, f"paper_table{suffix}.md")
    plines = [f"# Table 4 -- Retrieval & Answer Quality by Configuration{title_suffix}", "",
              "| Configuration | Recall@5 | NDCG@5 | Faithfulness | Unsupported rate |",
              "|---|---|---|---|---|"]
    for display, _ in RETRIEVAL_CONFIGS:
        ret = retrieval_summary[display]["overall"]
        base_name = display.split(" ")[0]
        aq = answer_summary.get(base_name, {}).get("quality", {})
        unsup = answer_summary.get(base_name, {}).get("unsupported", {})
        plines.append(f"| {display} | {ret['recall@5']} | {ret['ndcg@5']} | "
                      f"{_fmt(aq.get('faithfulness'))} | {_fmt(unsup.get('unsupported_answer_rate'))} |")
    if answer_data.get("full_system"):
        ret = compute_retrieval_metrics(answer_data["full_system"])["overall"]
        aq = answer_summary["full_system"]["quality"]
        unsup = answer_summary["full_system"]["unsupported"]
        plines.append(f"| full_system (REAL, with-LLM) | {ret['recall@5']} | {ret['ndcg@5']} | "
                      f"{_fmt(aq.get('faithfulness'))} | {_fmt(unsup.get('unsupported_answer_rate'))} |")
    with open(paper_path, "w", encoding="utf-8") as f:
        f.write("\n".join(plines) + "\n")
    print(f"Wrote {paper_path}")

    print("\n" + "\n".join(lines[:20]))


if __name__ == "__main__":
    main()
