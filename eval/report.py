"""
Aggregates eval/results.json (written by eval/run_ablation.py) into a
readable per-configuration summary, plus a short note -- computed from
the real recorded numbers, not asserted -- on which configuration jump
was the biggest for each retrieval metric.
"""

import json
import os
from collections import defaultdict

RESULTS_PATH = os.path.join(os.path.dirname(__file__), "results.json")

# Order matters for the "biggest jump" comparison: each entry is compared
# against the one before it, mirroring the architectural layers being
# added one at a time.
CONFIG_ORDER = ["vector_only", "bm25_only", "hybrid_no_rerank", "hybrid_rerank", "full_ark"]
CONFIG_LABELS = {
    "vector_only": "Vector-only (FAISS)",
    "bm25_only": "BM25-only",
    "hybrid_no_rerank": "Hybrid (RRF, no rerank)",
    "hybrid_rerank": "Hybrid + Reranking",
    "full_ark": "Full ARK",
}
RETRIEVAL_CATEGORIES = ("factual", "comparative", "multi_hop")  # out_of_scope has no gold chunks to retrieve


def load_results() -> list:
    with open(RESULTS_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def aggregate(results: list, categories=None) -> dict:
    """Per-config average recall/precision/mrr (+ confidence where present), optionally filtered by category."""
    by_config = defaultdict(lambda: {"recall": [], "precision": [], "mrr": [], "confidence": [], "knowledge_gap": []})
    for r in results:
        if categories is not None and r["category"] not in categories:
            continue
        cfg = by_config[r["config"]]
        cfg["recall"].append(r["recall@5"])
        cfg["precision"].append(r["precision@5"])
        cfg["mrr"].append(r["mrr"])
        if r.get("confidence") is not None:
            cfg["confidence"].append(r["confidence"])
        if r.get("knowledge_gap") is not None:
            cfg["knowledge_gap"].append(r["knowledge_gap"])

    summary = {}
    for config, vals in by_config.items():
        n = len(vals["recall"])
        summary[config] = {
            "n": n,
            "recall@5": sum(vals["recall"]) / n if n else 0.0,
            "precision@5": sum(vals["precision"]) / n if n else 0.0,
            "mrr": sum(vals["mrr"]) / n if n else 0.0,
            "confidence": (sum(vals["confidence"]) / len(vals["confidence"])) if vals["confidence"] else None,
            "knowledge_gap_rate": (sum(vals["knowledge_gap"]) / len(vals["knowledge_gap"])) if vals["knowledge_gap"] else None,
        }
    return summary


def print_table(summary: dict, title: str) -> None:
    print(f"\n{title}")
    print("-" * len(title))
    header = f"{'Configuration':<26}{'n':>4}{'Recall@5':>10}{'Precision@5':>13}{'MRR':>8}{'Confidence':>12}"
    print(header)
    print("-" * len(header))
    for config in CONFIG_ORDER:
        if config not in summary:
            continue
        s = summary[config]
        conf_str = f"{s['confidence']:.2f}" if s["confidence"] is not None else "n/a"
        print(f"{CONFIG_LABELS[config]:<26}{s['n']:>4}{s['recall@5']:>10.2f}{s['precision@5']:>13.2f}"
              f"{s['mrr']:>8.2f}{conf_str:>12}")


def biggest_jumps(summary: dict) -> list:
    """For each metric, find the single largest step-to-step change across CONFIG_ORDER, computed from real numbers."""
    notes = []
    for metric, label in [("recall@5", "Recall@5"), ("precision@5", "Precision@5"), ("mrr", "MRR")]:
        best = None
        for i in range(1, len(CONFIG_ORDER)):
            prev_cfg, cur_cfg = CONFIG_ORDER[i - 1], CONFIG_ORDER[i]
            if prev_cfg not in summary or cur_cfg not in summary:
                continue
            delta = summary[cur_cfg][metric] - summary[prev_cfg][metric]
            if best is None or abs(delta) > abs(best[2]):
                best = (prev_cfg, cur_cfg, delta)
        if best:
            prev_cfg, cur_cfg, delta = best
            direction = "improved" if delta >= 0 else "dropped"
            notes.append(
                f"- {label}: the biggest single-step change was {CONFIG_LABELS[prev_cfg]} -> "
                f"{CONFIG_LABELS[cur_cfg]}, which {direction} it by {abs(delta):.2f} "
                f"({summary[prev_cfg][metric]:.2f} -> {summary[cur_cfg][metric]:.2f})."
            )
    return notes


def print_out_of_scope_section(results: list) -> None:
    oos = [r for r in results if r["category"] == "out_of_scope" and r["config"] == "full_ark"]
    if not oos:
        return
    print("\nOut-of-scope items (Full ARK only -- these have no gold chunk to retrieve by design;")
    print("the interesting signal here is confidence/knowledge-gap behavior, not Recall/Precision/MRR):")
    print("-" * 78)
    for r in oos:
        conf = r["confidence"]
        gap = r["knowledge_gap"]
        print(f"  {r['item_id']:16} confidence={conf:.2f}  knowledge_gap={gap}")
    confidences = [r["confidence"] for r in oos if r["confidence"] is not None]
    gaps = [r["knowledge_gap"] for r in oos if r["knowledge_gap"] is not None]
    if confidences:
        print(f"\n  Average confidence on out-of-scope questions: {sum(confidences)/len(confidences):.2f}")
    if gaps:
        print(f"  Knowledge-gap flagged on {sum(gaps)}/{len(gaps)} out-of-scope questions.")


def main():
    results = load_results()

    overall = aggregate(results, categories=RETRIEVAL_CATEGORIES)
    print_table(overall, "Overall (factual + comparative + multi_hop -- out_of_scope excluded, see below)")

    for category in RETRIEVAL_CATEGORIES:
        cat_summary = aggregate(results, categories=[category])
        if cat_summary:
            print_table(cat_summary, f"Category: {category}")

    print_out_of_scope_section(results)

    print("\nBiggest configuration-to-configuration jumps (real numbers, computed above):")
    for note in biggest_jumps(overall):
        print(note)


if __name__ == "__main__":
    main()
