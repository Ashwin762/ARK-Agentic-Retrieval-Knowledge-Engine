"""
Aggregates eval/full_stack_results.json (written by eval/run_full_stack_
benchmark.py) into the Results-section table: rows = the 4 retrieval
configurations, columns = Recall@5, Recall@10, MRR, Faithfulness, Answer
Relevance -- real averages over eval/benchmark.py's 18 hand-labeled
questions. Prints a plain-text table and a LaTeX booktabs table (IEEE
style) from the same aggregated numbers.

Recall@5/Recall@10/MRR are averaged over the 15 in-scope questions only
(factual + comparative + multi_hop) -- same RETRIEVAL_CATEGORIES
precedent eval/report.py already established: metrics.py's recall_at_k()/
mrr() return 0.0 for the 3 out_of_scope items by design (no gold chunk
exists), so including them would report a "failure" that isn't a real
retrieval-quality signal.

Faithfulness/Answer Relevance are averaged over all 18 questions --
generation honesty is a real, meaningful signal even on out_of_scope
items (does the model correctly decline rather than confabulate?).
Individual records where app.evaluator.evaluate_answer() degraded to its
internal fallback (a real Groq failure it swallows rather than raises --
see evaluate_answer()'s own except-Exception branch) have no faithfulness/
relevance score at all (None) and are excluded from that average, not
counted as 0 -- counted separately below as "degraded" so the report
stays honest about incomplete data rather than silently averaging it in
as a failure.
"""

import json
import os
from collections import defaultdict

RESULTS_PATH = os.path.join(os.path.dirname(__file__), "full_stack_results.json")

CONFIG_ORDER = ["bm25_only", "vector_only", "hybrid_no_rerank", "hybrid_rerank"]
CONFIG_LABELS = {
    "bm25_only": "BM25-only",
    "vector_only": "Dense retrieval only",
    "hybrid_no_rerank": "Hybrid (RRF, no rerank)",
    "hybrid_rerank": "Hybrid + Reranking",
}
RETRIEVAL_CATEGORIES = ("factual", "comparative", "multi_hop")  # out_of_scope excluded -- see module docstring


def load_results() -> list:
    with open(RESULTS_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def aggregate(results: list) -> dict:
    by_config = defaultdict(lambda: {
        "recall@5": [], "recall@10": [], "mrr": [],
        "faithfulness": [], "relevance": [],
        "n_retrieval": 0, "n_generation": 0, "n_degraded": 0,
    })
    for r in results:
        cfg = by_config[r["config"]]
        if r["category"] in RETRIEVAL_CATEGORIES:
            cfg["recall@5"].append(r["recall@5"])
            cfg["recall@10"].append(r["recall@10"])
            cfg["mrr"].append(r["mrr"])
            cfg["n_retrieval"] += 1

        cfg["n_generation"] += 1
        if r.get("faithfulness") is not None and r.get("relevance") is not None:
            cfg["faithfulness"].append(r["faithfulness"])
            cfg["relevance"].append(r["relevance"])
        else:
            cfg["n_degraded"] += 1

    summary = {}
    for config, vals in by_config.items():
        n_r = len(vals["recall@5"])
        n_f = len(vals["faithfulness"])
        summary[config] = {
            "n_retrieval": vals["n_retrieval"],
            "n_generation": vals["n_generation"],
            "n_degraded": vals["n_degraded"],
            "recall@5": sum(vals["recall@5"]) / n_r if n_r else None,
            "recall@10": sum(vals["recall@10"]) / n_r if n_r else None,
            "mrr": sum(vals["mrr"]) / n_r if n_r else None,
            "faithfulness": sum(vals["faithfulness"]) / n_f if n_f else None,
            "relevance": sum(vals["relevance"]) / n_f if n_f else None,
        }
    return summary


def _fmt(x, decimals=3):
    return f"{x:.{decimals}f}" if x is not None else "n/a"


def print_table(summary: dict, total_items: int, total_expected: int = 18) -> None:
    partial_note = "" if total_items >= total_expected else f"  *** PARTIAL: {total_items}/{total_expected} questions ***"
    title = f"Retrieval benchmark: 4 configurations x eval/benchmark.py ({total_items} of {total_expected} real questions run){partial_note}"
    print(f"\n{title}")
    print("=" * len(title))
    header = f"{'Configuration':<26}{'Recall@5':>10}{'Recall@10':>11}{'MRR':>8}{'Faithfulness':>14}{'AnswerRel.':>12}"
    print(header)
    print("-" * len(header))
    for config in CONFIG_ORDER:
        if config not in summary:
            continue
        s = summary[config]
        print(
            f"{CONFIG_LABELS[config]:<26}{_fmt(s['recall@5']):>10}{_fmt(s['recall@10']):>11}"
            f"{_fmt(s['mrr']):>8}{_fmt(s['faithfulness']):>14}{_fmt(s['relevance']):>12}"
        )
    print("-" * len(header))
    any_cfg = next(iter(summary.values()))
    print(f"Recall@5/Recall@10/MRR averaged over n={any_cfg['n_retrieval']} in-scope questions "
          f"(factual+comparative+multi_hop; out_of_scope excluded -- no gold chunk by design).")
    print(f"Faithfulness/Answer Relevance averaged over n={any_cfg['n_generation']} questions (all categories).")
    total_degraded = sum(s["n_degraded"] for s in summary.values())
    if total_degraded:
        print(f"NOTE: {total_degraded} record(s) had no evaluator score (real Groq call failure inside "
              f"evaluate_answer()'s own fallback path) and were excluded from the Faithfulness/Relevance "
              f"average, not counted as 0.")


def latex_table(summary: dict, total_items: int, total_expected: int = 18) -> str:
    n_retrieval = next(iter(summary.values()))["n_retrieval"]
    n_generation = next(iter(summary.values()))["n_generation"]
    partial_clause = "" if total_items >= total_expected else f" PARTIAL RUN: {total_items}/{total_expected} questions completed."
    lines = []
    lines.append(r"\begin{table}[t]")
    lines.append(r"\centering")
    lines.append(r"\caption{Retrieval benchmark results across four configurations "
                 rf"({total_items} hand-labeled questions;{partial_clause} Recall@5/Recall@10/MRR over the "
                 rf"{n_retrieval} in-scope questions, Faithfulness/Answer Relevance over all {n_generation}).}}")
    lines.append(r"\label{tab:retrieval-benchmark}")
    lines.append(r"\begin{tabular}{lccccc}")
    lines.append(r"\toprule")
    lines.append(r"Configuration & Recall@5 & Recall@10 & MRR & Faithfulness & Answer Relevance \\")
    lines.append(r"\midrule")
    for config in CONFIG_ORDER:
        if config not in summary:
            continue
        s = summary[config]
        label = CONFIG_LABELS[config].replace("&", r"\&")
        lines.append(
            f"{label} & {_fmt(s['recall@5'])} & {_fmt(s['recall@10'])} & {_fmt(s['mrr'])} & "
            f"{_fmt(s['faithfulness'])} & {_fmt(s['relevance'])} \\\\"
        )
    lines.append(r"\bottomrule")
    lines.append(r"\end{tabular}")
    lines.append(r"\end{table}")
    return "\n".join(lines)


def main():
    results = load_results()
    summary = aggregate(results)
    total_items = len(set(r["item_id"] for r in results))
    categories_present = sorted(set(r["category"] for r in results))
    print_table(summary, total_items)
    print(f"Categories represented in this data: {categories_present}")
    print("\n\nLaTeX (booktabs, IEEE-style):\n")
    print(latex_table(summary, total_items))


if __name__ == "__main__":
    main()
