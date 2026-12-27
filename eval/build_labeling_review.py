"""
Generates eval/labeling_review.md: every question in questions.json next
to its gold passage(s) (the real chunk text, quoted in full, not just
the short matching substring) so a human reviewer can check each label
quickly. Run after build_questions.py.

Run: python eval/build_labeling_review.py
"""

import json
import os

CORPUS_DIR = os.path.join(os.path.dirname(__file__), "corpus")
QUESTIONS_PATH = os.path.join(os.path.dirname(__file__), "questions.json")
OUT_PATH = os.path.join(os.path.dirname(__file__), "labeling_review.md")


def main():
    with open(QUESTIONS_PATH, "r", encoding="utf-8") as f:
        questions = json.load(f)
    with open(os.path.join(CORPUS_DIR, "chunks_manifest.json"), "r", encoding="utf-8") as f:
        chunks = {c["chunk_id"]: c["text"] for c in json.load(f)}

    lines = [
        "# Labeling Review -- ARK Retrieval Benchmark",
        "",
        "**Status: DRAFT, NOT HUMAN-VERIFIED.** Every gold label below was "
        "drafted by Claude (not a human) from a close reading of the real "
        "extracted PDF text, and every quoted gold passage is copied "
        "verbatim from a real chunk of the fixed corpus "
        "(`eval/corpus/chunks_manifest.json`) -- confirmed by an automated "
        "substring check in `eval/build_questions.py`, not retyped by hand. "
        "That automated check only proves the quote exists in the chunk; "
        "it does NOT prove the quote actually answers the question "
        "correctly, or that the chunk is the *best* gold evidence rather "
        "than just *a* match. A human reviewer must check both before "
        "`questions.json`'s `human_verified` flag is set to `true`. Do not "
        "report results from this benchmark as final until that happens.",
        "",
        "For each question below: the question, the reference answer, "
        "every gold chunk id, and the FULL text of each gold chunk (not "
        "just the matched substring) so the reviewer can judge the whole "
        "context, not a cherry-picked snippet.",
        "",
        "---",
        "",
    ]

    by_category = {}
    for q in questions:
        by_category.setdefault(q["category"], []).append(q)

    for category in ("factual", "comparative", "multi_hop", "unanswerable"):
        items = by_category.get(category, [])
        lines.append(f"## {category} ({len(items)})")
        lines.append("")
        for q in items:
            lines.append(f"### {q['id']}")
            lines.append(f"**Question:** {q['question']}")
            lines.append("")
            lines.append(f"**Reference answer:** {q['reference_answer'] if q['reference_answer'] else '*(none -- unanswerable from this corpus)*'}")
            lines.append("")
            lines.append(f"**Notes:** {q['notes'] if q['notes'] else '*(none)*'}")
            lines.append("")
            if q["gold_chunk_ids"]:
                lines.append(f"**Gold chunk id(s):** {', '.join(q['gold_chunk_ids'])}")
                lines.append("")
                for cid in q["gold_chunk_ids"]:
                    text = chunks.get(cid, "*(MISSING -- chunk id not found in chunks_manifest.json)*")
                    lines.append(f"> **{cid}:**")
                    lines.append(">")
                    for line in text.strip().splitlines():
                        lines.append(f"> {line}")
                    lines.append("")
            else:
                lines.append("**Gold chunk id(s):** none (unanswerable from this corpus by design)")
                lines.append("")
            lines.append("**Reviewer verdict:** [ ] correct &nbsp;&nbsp; [ ] needs fix: ___________________")
            lines.append("")
            lines.append("---")
            lines.append("")

    with open(OUT_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"Wrote {OUT_PATH} ({len(questions)} questions)")


if __name__ == "__main__":
    main()
