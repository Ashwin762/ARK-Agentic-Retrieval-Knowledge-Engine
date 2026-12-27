"""
Generates eval/heldout_review.html -- the human review sheet for the
held-out question set (eval/heldout_questions.json), reusing
eval/build_labeling_review_html.py's page builder UNCHANGED (same page,
different question/corpus files and a distinct localStorage key, so
reviewing this set never collides with eval/labeling_review.html's own
saved progress).

Per the core-research task's explicit instruction: the router (or any
retrieval config) must NOT be run against eval/heldout_questions.json
until this review sheet says every label is verified. See
eval/apply_labeling_review.py for how an exported verdict file is
applied -- it already works unchanged against any questions.json-shaped
file, so it's reused as-is for this one too (pass the held-out paths as
its CLI arguments when you're ready to apply verdicts).

Run: python eval/build_heldout_review_html.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from eval.build_labeling_review_html import build_review_html

HELDOUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "heldout_corpus")
QUESTIONS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "heldout_questions.json")
CHUNKS_MANIFEST_PATH = os.path.join(HELDOUT_DIR, "chunks_manifest.json")
OUT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "heldout_review.html")


def main():
    build_review_html(
        questions_path=QUESTIONS_PATH,
        chunks_manifest_path=CHUNKS_MANIFEST_PATH,
        out_path=OUT_PATH,
        title="ARK Held-Out Router Evaluation -- Labeling Review",
        storage_key="ark_heldout_review_v1",
    )


if __name__ == "__main__":
    main()
