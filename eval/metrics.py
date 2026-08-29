"""
Pure retrieval-metric functions -- no I/O, no API calls. This is the
part everything else in eval/ is built on, so it's covered by a
dedicated fast unit test file (tests/test_eval_metrics.py) rather than
just trusted by inspection.

gold_substring may be a single string or a list of acceptable
substrings (any match counts as a hit) -- some benchmark items are
legitimately grounded in more than one distinct phrase (e.g. a
multi-hop question spanning two chunks).
"""


def _as_list(gold_substring) -> list:
    return gold_substring if isinstance(gold_substring, list) else [gold_substring]


def _chunk_contains_gold(chunk_text: str, substrings: list) -> bool:
    lowered = chunk_text.lower()
    return any(s.lower() in lowered for s in substrings)


def recall_at_k(retrieved_chunks: list, gold_substring, k: int) -> float:
    """
    1.0 if any chunk containing gold_substring appears in the top k
    retrieved chunks, else 0.0. Returns 0.0 for an empty gold_substring
    list (nothing to find, by design -- see out_of_scope benchmark items).
    """
    substrings = _as_list(gold_substring)
    if not substrings:
        return 0.0
    for chunk in retrieved_chunks[:k]:
        if _chunk_contains_gold(chunk, substrings):
            return 1.0
    return 0.0


def precision_at_k(retrieved_chunks: list, gold_substring, k: int) -> float:
    """
    Fraction of the top k retrieved chunks that contain gold_substring.
    Returns 0.0 if the top-k slice is empty (nothing was retrieved) or
    gold_substring is an empty list.
    """
    substrings = _as_list(gold_substring)
    top_k = retrieved_chunks[:k]
    if not top_k or not substrings:
        return 0.0
    relevant = sum(1 for chunk in top_k if _chunk_contains_gold(chunk, substrings))
    return relevant / len(top_k)


def mrr(retrieved_chunks: list, gold_substring) -> float:
    """
    Reciprocal rank (1/rank, 1-indexed) of the first retrieved chunk
    containing gold_substring. 0.0 if none of the retrieved chunks
    contain it, or gold_substring is an empty list.
    """
    substrings = _as_list(gold_substring)
    if not substrings:
        return 0.0
    for i, chunk in enumerate(retrieved_chunks, start=1):
        if _chunk_contains_gold(chunk, substrings):
            return 1.0 / i
    return 0.0
