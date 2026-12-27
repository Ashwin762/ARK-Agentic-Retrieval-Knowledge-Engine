"""
Deterministic (ZERO LLM calls) measurement of app.tool_shortlist's
recall@k against eval/nl_routing.jsonl's 60 real phrases -- the
"fix tool-selection scaling and routing without touching safety code"
task's explicit requirement #2.

Recall@k here means: for a phrase with one or more acceptable
expected_tools, does AT LEAST ONE of them appear in the real top-k
shortlist (app.tool_shortlist.rank_tools, the exact function
app.agent_runtime.AgentRuntime._create_plan calls)? Measured only over
the 50 POSITIVE phrases (a real expected tool exists) -- the 10
NEGATIVE phrases (expected_tools: []) have no tool to recall by
definition, and are reported separately (what the shortlist offered
anyway, since the planner -- not this module -- is what actually
decides to use none of them).

Runs with every ARK_ALLOW_* opt-in flag enabled, so the full real tool
catalog (including clipboard/screen-read, which are off by default in
production) is available to rank against -- this measures the RANKING
algorithm's recall, not deployment-time registration gating (that is
separately covered by tests/test_phase2_registration_and_policy.py's
flag-off-means-absent tests).

Run: python eval/measure_shortlist_recall.py
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

for flag in (
    "ARK_ALLOW_DESKTOP_INPUT", "ARK_ALLOW_BROWSER", "ARK_ALLOW_FULL_DISK_ACCESS",
    "ARK_ALLOW_CLIPBOARD_READ", "ARK_ALLOW_CLIPBOARD_WRITE", "ARK_ALLOW_SCREEN_READ",
):
    os.environ[flag] = "1"

from app.tool_registry import ToolRegistry, register_default_tools
from app.tool_shortlist import rank_tools, DEFAULT_SHORTLIST_K

EVAL_DIR = os.path.dirname(os.path.abspath(__file__))
DATASET_PATH = os.path.join(EVAL_DIR, "nl_routing.jsonl")


def load_dataset() -> list:
    with open(DATASET_PATH, "r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def run(k: int = DEFAULT_SHORTLIST_K) -> dict:
    registry = ToolRegistry()
    register_default_tools(registry)
    tools = registry.list_tools()

    dataset = load_dataset()
    positives = [r for r in dataset if r["expected_tools"]]
    negatives = [r for r in dataset if not r["expected_tools"]]

    hits, misses = [], []
    for row in positives:
        shortlist = rank_tools(row["phrase"], tools, k=k)
        if any(t in shortlist for t in row["expected_tools"]):
            hits.append(row["phrase"])
        else:
            misses.append({"phrase": row["phrase"], "expected": row["expected_tools"], "got": shortlist})

    recall = len(hits) / len(positives) if positives else 1.0

    negative_report = []
    for row in negatives:
        shortlist = rank_tools(row["phrase"], tools, k=k)
        negative_report.append({"phrase": row["phrase"], "shortlisted": shortlist})

    return {
        "k": k,
        "total_positive": len(positives),
        "total_negative": len(negatives),
        "hits": len(hits),
        "recall_at_k": recall,
        "misses": misses,
        "negative_report": negative_report,
    }


def main():
    result = run()
    print(f"Shortlist recall@{result['k']}: {result['hits']}/{result['total_positive']} "
          f"= {result['recall_at_k']:.1%}")
    if result["misses"]:
        print(f"\n{len(result['misses'])} FAILING phrase(s):")
        for m in result["misses"]:
            print(f"  phrase={m['phrase']!r} expected one of {m['expected']} -- got {m['got']}")
    else:
        print("\nNo failing phrases.")

    print(f"\n{result['total_negative']} negative (no-tool-expected) phrases -- what the shortlist offered anyway "
          "(the planner, not this module, decides whether to use any of them):")
    for n in result["negative_report"]:
        print(f"  phrase={n['phrase']!r} -> {n['shortlisted']}")


if __name__ == "__main__":
    main()
