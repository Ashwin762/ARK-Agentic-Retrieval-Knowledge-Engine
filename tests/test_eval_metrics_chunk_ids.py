"""
Unit tests for eval/metrics_chunk_ids.py's pure retrieval-metric
functions (recall@k, ndcg@k, mrr operating on chunk IDs, used by the
paper retrieval benchmark). No API calls, no I/O.
"""

import math

import pytest

from eval.metrics_chunk_ids import recall_at_k, ndcg_at_k, mrr


# ── recall_at_k ───────────────────────────────────────────────────────

def test_recall_at_k_all_gold_found_in_top_k():
    assert recall_at_k(["a", "b", "c"], ["a", "b"], k=3) == 1.0


def test_recall_at_k_partial_gold_found():
    """2 gold chunks, only 1 appears in top-k -> 0.5, not a binary hit/miss."""
    assert recall_at_k(["a", "x", "y"], ["a", "b"], k=3) == 0.5


def test_recall_at_k_respects_k_cutoff():
    assert recall_at_k(["x", "y", "a"], ["a"], k=2) == 0.0
    assert recall_at_k(["x", "y", "a"], ["a"], k=3) == 1.0


def test_recall_at_k_empty_gold_returns_zero():
    assert recall_at_k(["a", "b"], [], k=5) == 0.0


def test_recall_at_k_empty_retrieved_returns_zero():
    assert recall_at_k([], ["a"], k=5) == 0.0


# ── ndcg_at_k ─────────────────────────────────────────────────────────

def test_ndcg_at_k_perfect_ranking_is_one():
    """Both gold items at ranks 1,2 -- the ideal ranking -- must score 1.0."""
    assert ndcg_at_k(["a", "b", "x"], ["a", "b"], k=3) == 1.0


def test_ndcg_at_k_single_gold_at_rank_one_is_one():
    assert ndcg_at_k(["a", "x", "y"], ["a"], k=3) == 1.0


def test_ndcg_at_k_lower_rank_scores_less_than_one():
    score_rank1 = ndcg_at_k(["a", "x"], ["a"], k=2)
    score_rank2 = ndcg_at_k(["x", "a"], ["a"], k=2)
    assert score_rank1 == 1.0
    assert 0.0 < score_rank2 < 1.0
    assert score_rank2 == pytest.approx(math.log2(2) / math.log2(3))


def test_ndcg_at_k_no_hits_is_zero():
    assert ndcg_at_k(["x", "y", "z"], ["a"], k=3) == 0.0


def test_ndcg_at_k_empty_gold_returns_zero():
    assert ndcg_at_k(["a", "b"], [], k=5) == 0.0


def test_ndcg_at_k_ideal_denominator_caps_at_k_not_total_gold_count():
    """3 gold items, k=2 -- IDCG uses only the best 2 positions (min(len(gold), k)),
    so finding 2 of 3 gold items at ranks 1,2 still scores a perfect 1.0."""
    assert ndcg_at_k(["a", "b"], ["a", "b", "c"], k=2) == 1.0


# ── mrr ───────────────────────────────────────────────────────────────

def test_mrr_hit_at_rank_one():
    assert mrr(["a", "x", "y"], ["a"]) == 1.0


def test_mrr_hit_at_rank_three():
    assert mrr(["x", "y", "a"], ["a"]) == pytest.approx(1 / 3)


def test_mrr_no_hit_is_zero():
    assert mrr(["x", "y", "z"], ["a"]) == 0.0


def test_mrr_empty_gold_returns_zero():
    assert mrr(["a", "b"], []) == 0.0


def test_mrr_takes_first_matching_rank_among_multiple_gold_items():
    """Gold = {a, c}; 'c' appears first at rank 2 -- MRR uses the FIRST hit, not the best gold item."""
    assert mrr(["x", "c", "a"], ["a", "c"]) == pytest.approx(1 / 2)
