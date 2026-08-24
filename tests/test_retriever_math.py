"""
Tests the Reciprocal Rank Fusion (RRF) math inside retriever.retrieve()
in isolation from real FAISS/BM25/embedding infrastructure.

retrieve() doesn't expose the RRF formula as a separate pure function —
it's inline, entangled with the module-level `index`/`bm25_index`/
`stored_chunks` globals and a real embed_text() call. Rather than
refactor retriever.py (explicitly protected as untouched core logic in
this project), these tests monkeypatch those globals with tiny fakes
that return a *known, hand-chosen* rank order, then call the real
retrieve() and check its output against independently hand-calculated
RRF scores (score = 1/(60+rank), missing rank falls back to 1000 — the
exact formula documented in retriever.py). This exercises the real
production code path with fully synthetic, deterministic inputs.
"""

import numpy as np
import pytest

from app import retriever


class FakeFaissIndex:
    """Always returns a fixed, caller-specified order of document indices."""

    def __init__(self, order):
        self.order = order

    def search(self, query_embedding, k):
        idx = self.order[:k]
        distances = np.arange(len(idx), dtype=np.float32).reshape(1, -1)
        indices = np.array(idx, dtype=np.int64).reshape(1, -1)
        return distances, indices


class FakeBM25Index:
    """Always returns a fixed, caller-specified score per document index."""

    def __init__(self, scores):
        self.scores = np.array(scores, dtype=np.float64)

    def get_scores(self, tokenized_query):
        return self.scores


def _install_fake_hybrid_index(monkeypatch, stored_chunks, semantic_order, bm25_scores):
    monkeypatch.setattr(retriever, "stored_chunks", stored_chunks)
    monkeypatch.setattr(retriever, "index", FakeFaissIndex(semantic_order))
    monkeypatch.setattr(retriever, "bm25_index", FakeBM25Index(bm25_scores))
    monkeypatch.setattr(retriever, "embed_text", lambda query: np.zeros(8, dtype=np.float32))


def _expected_rrf(sem_rank, bm25_rank, k=60):
    """The formula documented in retriever.py: score = 1/(k+rank); absence falls back to rank 1000."""
    return 1 / (k + (sem_rank if sem_rank is not None else 1000)) + \
           1 / (k + (bm25_rank if bm25_rank is not None else 1000))


def test_rrf_fuses_known_ranks_into_hand_calculated_order(monkeypatch):
    """
    6 documents; top_k=3 means each ranker's window is top_k*2=6, i.e. both
    rankers cover the full set. Semantic order: [0,1,2,3,4,5] (doc0 best).
    BM25 scores chosen so its rank order is [2,0,4,1,5,3] (doc2 best).

    Hand-calculated RRF scores (k=60, score=1/(60+sem_rank)+1/(60+bm25_rank)):
      doc0: sem=1,bm25=2 -> 1/61+1/62 = 0.03252247
      doc1: sem=2,bm25=4 -> 1/62+1/64 = 0.03175403
      doc2: sem=3,bm25=1 -> 1/63+1/61 = 0.03226646
      doc3: sem=4,bm25=6 -> 1/64+1/66 = 0.03077652
      doc4: sem=5,bm25=3 -> 1/65+1/63 = 0.03125763
      doc5: sem=6,bm25=5 -> 1/66+1/65 = 0.03053613
    Descending order: doc0 > doc2 > doc1 > doc4 > doc3 > doc5
    """
    stored_chunks = [f"doc{i}" for i in range(6)]
    semantic_order = [0, 1, 2, 3, 4, 5]
    bm25_scores = [5.0, 3.0, 6.0, 1.0, 4.0, 2.0]  # argsort-desc -> [2, 0, 4, 1, 5, 3]
    _install_fake_hybrid_index(monkeypatch, stored_chunks, semantic_order, bm25_scores)

    results = retriever.retrieve("anything", top_k=3)

    assert [r["chunk"] for r in results] == ["doc0", "doc2", "doc1"]
    assert [r["rank"] for r in results] == [1, 2, 3]

    sem_ranks = {0: 1, 1: 2, 2: 3, 3: 4, 4: 5, 5: 6}
    bm25_ranks = {2: 1, 0: 2, 4: 3, 1: 4, 5: 5, 3: 6}
    expected = [
        _expected_rrf(sem_ranks[0], bm25_ranks[0]),
        _expected_rrf(sem_ranks[2], bm25_ranks[2]),
        _expected_rrf(sem_ranks[1], bm25_ranks[1]),
    ]
    for r, exp in zip(results, expected):
        assert r["score"] == pytest.approx(exp)

    assert results[0]["sem_rank"] == 1 and results[0]["bm25_rank"] == 2
    assert results[1]["sem_rank"] == 3 and results[1]["bm25_rank"] == 1
    assert results[2]["sem_rank"] == 2 and results[2]["bm25_rank"] == 4


def test_rrf_handles_document_present_in_only_one_ranker(monkeypatch):
    """
    10 documents, top_k=2 (window = top_k*2 = 4). Semantic window keeps
    docs[0..3] (ranks 1-4); BM25 window keeps docs[4..7] (ranks 1-4) —
    fully disjoint, so every candidate is present in exactly ONE ranker,
    never both. doc0 (semantic rank 1) and doc4 (bm25 rank 1) both score
    1/61 + 1/1060 (their own best rank + the 1000 fallback for total
    absence from the other ranker) — an exact tie, so both land in the
    top 2 regardless of tie-break order; we assert on each individually
    by chunk name rather than relying on their relative order.
    """
    stored_chunks = [f"doc{i}" for i in range(10)]
    semantic_order = list(range(10))  # window keeps docs 0-3
    # scores chosen so argsort-desc gives bm25 order [4, 5, 6, 7, 9, 8, 3, 2, 1, 0]
    # (only the first 4 -- the window -- matter: docs 4,5,6,7 at ranks 1-4)
    bm25_scores = [0, 0, 0, 0, 10, 9, 8, 7, 0, 0]
    _install_fake_hybrid_index(monkeypatch, stored_chunks, semantic_order, bm25_scores)

    results = retriever.retrieve("anything", top_k=2)
    by_chunk = {r["chunk"]: r for r in results}

    assert set(by_chunk.keys()) == {"doc0", "doc4"}

    # doc0: present in semantic only (rank 1), absent from bm25 entirely
    assert by_chunk["doc0"]["sem_rank"] == 1
    assert by_chunk["doc0"]["bm25_rank"] == "—"
    assert by_chunk["doc0"]["score"] == pytest.approx(_expected_rrf(1, None))

    # doc4: present in bm25 only (rank 1), absent from semantic entirely
    assert by_chunk["doc4"]["sem_rank"] == "—"
    assert by_chunk["doc4"]["bm25_rank"] == 1
    assert by_chunk["doc4"]["score"] == pytest.approx(_expected_rrf(None, 1))

    # Both formulas reduce to the same value (1/61 + 1/1060) by construction
    assert by_chunk["doc0"]["score"] == pytest.approx(by_chunk["doc4"]["score"])


def test_retrieve_returns_empty_list_when_no_vector_store_exists(monkeypatch, tmp_path):
    """No index built yet and nothing on disk to load -> retrieve() returns [] cleanly."""
    monkeypatch.setattr(retriever, "index", None)
    monkeypatch.setattr(retriever, "stored_chunks", [])
    monkeypatch.setattr(retriever, "bm25_index", None)
    monkeypatch.setattr(retriever, "VECTOR_STORE_PATH", str(tmp_path / "does_not_exist.faiss"))
    monkeypatch.setattr(retriever, "CHUNKS_PATH", str(tmp_path / "does_not_exist.pkl"))

    assert retriever.retrieve("anything", top_k=5) == []


def test_rerank_returns_empty_list_for_empty_candidates():
    """rerank() must short-circuit on an empty candidate list without touching the cross-encoder."""
    assert retriever.rerank("anything", [], top_k=5) == []
