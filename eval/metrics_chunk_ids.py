"""
Pure retrieval-metric functions operating on chunk IDs (not substrings)
-- standard textbook definitions, no I/O, no API calls. Used by the
paper retrieval benchmark (questions.json's gold_chunk_ids), separate
from eval/metrics.py (the OLD substring-based metrics, still used by
eval/run_ablation.py's single-document benchmark.py -- left untouched).

All three functions return 0.0 for an empty gold_chunk_ids (nothing to
find, by design -- unanswerable questions).
"""

import math


def recall_at_k(retrieved_chunk_ids: list, gold_chunk_ids: list, k: int) -> float:
    """
    Standard Recall@k: |top-k retrieved ∩ gold| / |gold|. NOT a binary
    hit/miss -- a question with 2 gold chunks where only 1 appears in
    the top-k scores 0.5, not 1.0.
    """
    if not gold_chunk_ids:
        return 0.0
    top_k = set(retrieved_chunk_ids[:k])
    gold = set(gold_chunk_ids)
    return len(top_k & gold) / len(gold)


def ndcg_at_k(retrieved_chunk_ids: list, gold_chunk_ids: list, k: int) -> float:
    """
    Standard NDCG@k with binary relevance (1 if a retrieved chunk_id is
    in gold_chunk_ids, else 0). DCG = sum(rel_i / log2(i+1)) for i=1..k
    (1-indexed rank); IDCG is the DCG of the ideal ranking (all gold
    items first, up to k or len(gold)). Returns 0.0 if gold_chunk_ids is
    empty (IDCG would be 0 -- undefined, treated as 0 by convention).
    """
    if not gold_chunk_ids:
        return 0.0
    gold = set(gold_chunk_ids)
    top_k = retrieved_chunk_ids[:k]

    dcg = sum(
        (1.0 / math.log2(i + 2))
        for i, cid in enumerate(top_k)
        if cid in gold
    )
    ideal_hits = min(len(gold), k)
    idcg = sum(1.0 / math.log2(i + 2) for i in range(ideal_hits))
    return dcg / idcg if idcg > 0 else 0.0


def mrr(retrieved_chunk_ids: list, gold_chunk_ids: list) -> float:
    """Reciprocal rank (1-indexed) of the first retrieved chunk_id that
    is in gold_chunk_ids. 0.0 if none found or gold_chunk_ids is empty."""
    if not gold_chunk_ids:
        return 0.0
    gold = set(gold_chunk_ids)
    for i, cid in enumerate(retrieved_chunk_ids, start=1):
        if cid in gold:
            return 1.0 / i
    return 0.0
