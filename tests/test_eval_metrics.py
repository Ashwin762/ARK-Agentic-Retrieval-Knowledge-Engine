"""
Unit tests for eval/metrics.py's pure retrieval-metric functions. No API
calls, no I/O -- this is the trustworthiness foundation the whole
ablation study is built on.
"""

import pytest

from eval.metrics import recall_at_k, precision_at_k, mrr

CHUNKS = [
    "Alpha document about cats and dogs.",
    "Beta document about the solar system.",
    "Gamma document mentions Python programming.",
    "Delta document about world history.",
    "Epsilon document about ocean life.",
]


# ── recall_at_k ───────────────────────────────────────────────────────

def test_recall_at_k_hit_at_top():
    assert recall_at_k(CHUNKS, "cats and dogs", k=3) == 1.0


def test_recall_at_k_hit_present_but_outside_k():
    assert recall_at_k(CHUNKS, "ocean life", k=2) == 0.0
    assert recall_at_k(CHUNKS, "ocean life", k=5) == 1.0


def test_recall_at_k_no_match_anywhere():
    assert recall_at_k(CHUNKS, "quantum computing", k=5) == 0.0


def test_recall_at_k_empty_candidate_list():
    assert recall_at_k([], "cats", k=5) == 0.0


def test_recall_at_k_empty_gold_substring_list():
    """Matches the out_of_scope benchmark items: nothing to find, by design."""
    assert recall_at_k(CHUNKS, [], k=5) == 0.0


def test_recall_at_k_case_insensitive():
    assert recall_at_k(CHUNKS, "CATS AND DOGS", k=1) == 1.0


def test_recall_at_k_accepts_list_of_substrings_any_match_counts():
    assert recall_at_k(CHUNKS, ["not present anywhere", "solar system"], k=2) == 1.0


# ── precision_at_k ────────────────────────────────────────────────────

def test_precision_at_k_all_top_k_relevant():
    all_relevant = ["cats and dogs here", "also cats and dogs", "cats and dogs again"]
    assert precision_at_k(all_relevant, "cats and dogs", k=3) == 1.0


def test_precision_at_k_partial_hit():
    assert precision_at_k(CHUNKS, "Python programming", k=5) == pytest.approx(1 / 5)


def test_precision_at_k_no_relevant():
    assert precision_at_k(CHUNKS, "quantum computing", k=5) == 0.0


def test_precision_at_k_empty_candidate_list():
    assert precision_at_k([], "cats", k=5) == 0.0


def test_precision_at_k_empty_gold_substring_list():
    assert precision_at_k(CHUNKS, [], k=5) == 0.0


def test_precision_at_k_only_considers_top_k_slice():
    # "ocean life" is at index 4 (5th item); k=3 must not see it.
    assert precision_at_k(CHUNKS, "ocean life", k=3) == 0.0


def test_precision_at_k_smaller_k_than_relevant_count():
    all_relevant = ["cats and dogs"] * 5
    assert precision_at_k(all_relevant, "cats and dogs", k=2) == 1.0


# ── mrr ───────────────────────────────────────────────────────────────

def test_mrr_first_position():
    assert mrr(CHUNKS, "cats and dogs") == 1.0


def test_mrr_third_position():
    assert mrr(CHUNKS, "Python programming") == pytest.approx(1 / 3)


def test_mrr_last_position():
    assert mrr(CHUNKS, "ocean life") == pytest.approx(1 / 5)


def test_mrr_no_match():
    assert mrr(CHUNKS, "quantum computing") == 0.0


def test_mrr_empty_candidate_list():
    assert mrr([], "cats") == 0.0


def test_mrr_empty_gold_substring_list():
    assert mrr(CHUNKS, []) == 0.0


def test_mrr_list_of_substrings_uses_earliest_matching_position():
    assert mrr(CHUNKS, ["not present at all", "Python programming"]) == pytest.approx(1 / 3)
