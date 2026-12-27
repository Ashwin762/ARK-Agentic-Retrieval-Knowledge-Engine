"""
Applies a reviewer's exported verdicts (from eval/labeling_review.html's
"Export verified labels" button) to eval/questions.json: sets
human_verified=true for every question marked "correct", leaves it false
(and appends the reviewer's note) for anything marked "needs fix" or not
yet reviewed. Never invents a verdict for a question the export doesn't
mention -- those are left exactly as they were.

Run: python eval/apply_labeling_review.py path/to/labeling_review_export.json [path/to/questions.json]
The second argument is optional and defaults to eval/questions.json --
pass eval/heldout_questions.json to apply a review of the held-out
router-evaluation set built by eval/build_heldout_questions.py instead.
"""

import json
import os
import sys

DEFAULT_QUESTIONS_PATH = os.path.join(os.path.dirname(__file__), "questions.json")


def main():
    if len(sys.argv) not in (2, 3):
        print("Usage: python eval/apply_labeling_review.py <exported_review.json> [questions.json]")
        sys.exit(1)

    export_path = sys.argv[1]
    questions_path = sys.argv[2] if len(sys.argv) == 3 else DEFAULT_QUESTIONS_PATH
    with open(export_path, "r", encoding="utf-8") as f:
        export_data = json.load(f)
    verdicts = export_data.get("verdicts", {})

    with open(questions_path, "r", encoding="utf-8") as f:
        questions = json.load(f)

    changed = 0
    flagged_for_fix = []
    for q in questions:
        v = verdicts.get(q["id"])
        if v is None:
            continue
        if v.get("verdict") == "correct":
            if not q["human_verified"]:
                q["human_verified"] = True
                changed += 1
        elif v.get("verdict") == "needs_fix":
            q["human_verified"] = False
            note = (v.get("note") or "").strip()
            if note:
                q["notes"] = (q.get("notes") or "") + f" [REVIEWER: needs fix -- {note}]"
            flagged_for_fix.append(q["id"])

    with open(questions_path, "w", encoding="utf-8") as f:
        json.dump(questions, f, indent=2)
        f.write("\n")

    n_verified = sum(1 for q in questions if q["human_verified"])
    print(f"Applied {len(verdicts)} verdict(s) from {export_path}.")
    print(f"Newly marked human_verified=true: {changed}")
    print(f"Total verified now: {n_verified} / {len(questions)}")
    if flagged_for_fix:
        print(f"Flagged needing a fix (still human_verified=false): {', '.join(flagged_for_fix)}")


if __name__ == "__main__":
    main()
